"""Контрольный пример. Только для выделенного стенда с базовыми настройками."""

import json
import time
from urllib.request import Request, urlopen


def api(path, body=None, method=None):
    req = Request(
        "http://127.0.0.1:8000/api/" + path,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
        method=method,
    )
    with urlopen(req, timeout=30) as resp:
        return json.load(resp)


def command(path, body, method=None):
    result = api(path, body, method)
    for _ in range(110):
        event = api("operations/" + result["operation_id"])
        if event["status"] != "running":
            print(path, event["status"], event["seconds"], event["error"], flush=True)
            if event["status"] != "success":
                raise RuntimeError(event["error"])
            return event
        time.sleep(2)
    raise TimeoutError(path)


def wait(n):
    for _ in range(65):
        s = api("cluster")
        if (
            s["api"]
            and not s["busy"]
            and s["replicas"] == s["ready"] == len(s["pods"]) == n
            and all(p["cpu"] is not None for p in s["pods"])
            and all(node["cpu"] is not None for node in s["nodes"])
        ):
            return s
        time.sleep(3)
    raise TimeoutError(s["decision"])


def manual():
    state = wait(2)
    name = "ledger-1"
    word = "Тула · KubeState"
    if api("demo/data?pod=" + name)["value"] not in ("", word):
        raise RuntimeError("На PVC уже есть пользовательские данные")
    command("demo/data", dict(pod=name, value=word))
    src = next(p["node"] for p in state["pods"] if p["name"] == name)
    dest = next(n["name"] for n in state["nodes"] if n["worker"] and n["name"] != src)
    result = command("migrations", dict(pod=name, target=dest))
    assert result["after"]["verified"]
    wait(2)
    command("scale", {"replicas": 1})
    wait(1)
    command("scale", {"replicas": 2})
    wait(2)
    assert api("demo/data?pod=" + name)["sha256"] == result["before"]["sha256"]
    print("PVC, PV, SHA-256 OK", flush=True)


def automatic():
    # Bound the controller to a single step in either direction.
    command("load", dict(target="app"))
    try:
        for _ in range(30):
            s = wait(2)
            if sum(p["cpu"] for p in s["pods"]) / 2 > 75:
                break
            time.sleep(3)
        else:
            raise TimeoutError("Не достигнут порог CPU")
        command(
            "scaling", dict(enabled=True, samples=1, min=2, max=3, cooldown=16), "PUT"
        )
        wait(3)
        command("load", dict(target=None))
        wait(2)
        print("AUTO 2 → 3 → 2 OK", flush=True)
    finally:
        if not api("cluster")["busy"]:
            command("reset", {})


if __name__ == "__main__":
    s = api("cluster")
    if (
        s["mode"] != "REAL"
        or s["load"]
        or s["scaling"]["enabled"]
        or s["migration"]["enabled"]
    ):
        raise RuntimeError("Нужен стенд REAL с отключёнными политиками и нагрузкой")
    manual()
    automatic()
