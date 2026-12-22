"""Запуск подготовленного локального стенда. Без установки, сборки и внешних запросов."""

import argparse
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time
from urllib.request import build_opener, ProxyHandler
import webbrowser

ROOT = Path(__file__).resolve().parents[1]
LOCAL = Path(os.environ["LOCALAPPDATA"])
HOME = LOCAL / "KubeState"
NODES = ["kubestate-control-plane", "kubestate-worker", "kubestate-worker2"]
HTTP = build_opener(ProxyHandler({}))


def run(*cmd, timeout=15):
    result = subprocess.run(
        cmd, capture_output=True, text=True, errors="replace", timeout=timeout
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or f"Ошибка команды {cmd[0]}")
    return result.stdout.strip()


def prepare():
    # Только известный локальный движок и кластер, созданный stand.ps1.
    os.environ.pop("DOCKER_HOST", None)
    os.environ["DOCKER_CONTEXT"] = "desktop-linux"
    docker_bin = Path(os.environ["ProgramFiles"]) / "Docker/Docker/resources/bin"
    os.environ["PATH"] = str(docker_bin) + os.pathsep + os.environ["PATH"]
    kind = shutil.which("kind") or next(
        (LOCAL / "Microsoft/WinGet/Packages").glob("Kubernetes.kind_*/kind.exe"), None
    )
    if not kind or not shutil.which("kubectl"):
        raise RuntimeError("Не найдены kind или kubectl. Используйте 2-Simulation.cmd.")
    config = HOME / "kubeconfig"
    marker = HOME / "control-id"
    if not config.is_file() or not marker.is_file():
        raise RuntimeError("На компьютере нет подготовленного кластера.")
    try:
        nodes = json.loads(run("docker", "inspect", *NODES))
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(
            "Запустите Docker Desktop, дождитесь запуска движка и повторите. Нужен сохранённый кластер kubestate."
        ) from exc
    if nodes[0]["Id"] != marker.read_text(encoding="utf-8-sig").strip() or any(
        n["Config"]["Labels"].get("io.x-k8s.kind.cluster") != "kubestate" for n in nodes
    ):
        raise RuntimeError("Не удалось подтвердить принадлежность узлов стенду.")
    for node in nodes:
        if node["State"]["Status"] in ("created", "exited"):
            run("docker", "start", node["Id"], timeout=60)
    # После перезапуска Docker порт управляющего узла может измениться.
    run(kind, "export", "kubeconfig", "--name", "kubestate", "--kubeconfig", config)
    kubectl = [
        "kubectl",
        "--kubeconfig",
        str(config),
        "--context",
        "kind-kubestate",
        "-n",
        "kubestate-demo",
    ]
    print("Ожидаю готовности узлов и панели…")
    deadline = time.monotonic() + 120
    while True:
        try:
            run(*kubectl, "--request-timeout=5s", "get", "nodes")
            break
        except RuntimeError:
            if time.monotonic() > deadline:
                raise
            time.sleep(3)
    run(
        *kubectl,
        "wait",
        "--for=condition=Ready",
        "node",
        *NODES,
        "--timeout=120s",
        timeout=130,
    )
    run(
        *kubectl,
        "rollout",
        "status",
        "deployment/manager",
        "--timeout=120s",
        timeout=130,
    )
    for worker in NODES[1:]:
        images = json.loads(
            run("docker", "exec", worker, "crictl", "images", "-o", "json")
        )["images"]
        tags = {tag for i in images for tag in i.get("repoTags", [])}
        for image in ("kubestate-demo:1", "kubestate:3", "metrics-server:v0.7.2"):
            if not any(t.endswith("/" + image) for t in tags):
                raise RuntimeError(
                    f"На {worker} нет локального образа {image}. Выберите 2-Simulation.cmd."
                )
    return kubectl


def read_state(url):
    with HTTP.open(url + "/api/cluster", timeout=3) as response:
        return json.load(response)


def ready(s):
    return (
        s["api"]
        and s["metrics"]
        and not s["busy"]
        and s["ready"] == s["replicas"] == len(s["pods"]) > 0
        and all(
            p["ready"] and p["cpu"] is not None and p["storage_status"] == "Bound"
            for p in s["pods"]
        )
        and sum(
            n["worker"] and n["ready"] and not n["cordoned"] and n["cpu"] is not None
            for n in s["nodes"]
        )
        == 2
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("real", "simulation"))
    parser.add_argument(
        "--check",
        action="store_true",
        help="Проверить и закрыть только запущенный этим скриптом процесс",
    )
    parser.add_argument("--port", type=int)
    args = parser.parse_args()
    real = args.mode == "real"
    port = args.port or (8000 if real else 8017)
    url = f"http://127.0.0.1:{port}"
    os.chdir(ROOT)
    if real:
        cmd = prepare() + [
            "port-forward",
            "--address",
            "127.0.0.1",
            "service/manager",
            f"{port}:8000",
        ]
    else:
        if not (ROOT / "frontend/dist/index.html").is_file():
            raise RuntimeError(
                "Нет готовой сборки интерфейса. Выполните npm.cmd --prefix frontend run build."
            )
        os.environ.update(
            MODE="SIMULATION", INTERVAL="4", DB=str(ROOT / "offline-simulation.db")
        )
        cmd = [
            sys.executable,
            "-m",
            "uvicorn",
            "backend.main:factory",
            "--factory",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--no-access-log",
        ]
    child = None
    try:
        # Пробное TCP-подключение без HTTP может оборвать kubectl port-forward.
        # Проверяем возможность занять адрес, не подключаясь к чужому процессу.
        with socket.socket() as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            try:
                sock.bind(("127.0.0.1", port))
                occupied = False
            except OSError:
                occupied = True
        if not occupied:
            child = subprocess.Popen(cmd)
        deadline = time.monotonic() + 90
        while True:
            if child and child.poll() is not None:
                raise RuntimeError("Локальная служба завершилась.")
            try:
                state = read_state(url)
            except (OSError, ValueError):
                if time.monotonic() > deadline or occupied:
                    raise RuntimeError(f"Нет ответа панели на {url}")
            else:
                if (
                    state.get("mode") != args.mode.upper()
                    or state.get("workload") != "ledger"
                ):
                    raise RuntimeError(f"Порт {port} занят другой службой.")
                if ready(state) or time.monotonic() > deadline:
                    break
            time.sleep(2)
        print(state["mode"], url, "· готовые реплики:", state["ready"])
        if not ready(state):
            print(
                "Нет свежих метрик, готовности или свободного контроллера. Проверьте обзор. Резерв — 2-Simulation.cmd."
            )
        if (
            state["load"]
            or state["scaling"]["enabled"]
            or state["migration"]["enabled"]
            or state["replicas"] != 2
        ):
            print(
                "Настройки отличаются от исходных. Перед показом проверьте раздел «Демонстрация»."
            )
        if args.check:
            return 0 if ready(state) else 1
        webbrowser.open(url)
        if child:
            print("Оставьте это окно открытым. Для завершения нажмите Ctrl+C.")
            code = child.wait()
            if real and code:
                print("Соединение с Pod прервалось. Откройте 1-Kubernetes.cmd повторно.")
            return code
        print("Панель уже запущена.")
        return 0
    finally:
        if child and child.poll() is None:
            child.terminate()
            child.wait(timeout=10)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        print("Ошибка запуска.", exc, "Инструкция по запуску — README.md")
        sys.exit(1)
