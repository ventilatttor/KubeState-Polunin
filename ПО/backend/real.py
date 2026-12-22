"""Адаптер выделенного стенда kind. Проверяет принадлежность объектов перед изменением."""
import hashlib
import os
import time
from datetime import datetime, timezone
from functools import cached_property
from ipaddress import ip_address

import requests
from kubernetes import client as k, config
from kubernetes.client.exceptions import ApiException
from kubernetes.utils.quantity import parse_quantity

from .settings import NAMES, stand

NS, APP, JOB = stand.namespace, stand.workload, "kubestate-load"
MANAGED, WORKER, LOCK = ("kubestate.io/" + x for x in ("managed", "worker", "cordon"))
WORKERS = set(stand.workers)
IMAGE = "kubestate-demo:1"
JOB_LABEL = {"kubestate.io/generator": "manager"}
TIMEOUT = (3, 8)


def check(valid, message):
    if not valid:
        raise ValueError(message)


def optional(fn, *args):
    try:
        return fn(*args, _request_timeout=TIMEOUT)
    except ApiException as e:
        if e.status != 404:
            raise


def ready(obj):
    return not obj.metadata.deletion_timestamp and any(
        c.type == "Ready" and c.status == "True" for c in obj.status.conditions or []
    )


def worker(node):
    labels = node.metadata.labels or {}
    return (node.metadata.name in WORKERS and labels.get(WORKER) == "true"
            and "node-role.kubernetes.io/control-plane" not in labels
            and "node-role.kubernetes.io/master" not in labels)


def eligible(node):
    return (worker(node) and ready(node) and not node.spec.unschedulable
            and LOCK not in (node.metadata.annotations or {})
            and not any(t.effect in ("NoSchedule", "NoExecute") for t in node.spec.taints or []))


def amount(resources, key):
    return float(parse_quantity((resources or {}).get(key, "0")))


def requested(spec, key):
    # Count restartable init sidecars both during initialization and at runtime.
    sidecars = peak = 0
    for c in spec.init_containers or []:
        val = amount(c.resources.requests, key)
        peak = max(peak, sidecars + val)
        if c.restart_policy == "Always":
            sidecars += val
    normal = sum(amount(c.resources.requests, key) for c in spec.containers)
    return max(peak, normal + sidecars) + amount(spec.overhead, key)


def capacity(node, pods, template):
    """Число свободных мест определяется самым дефицитным ресурсом узла."""
    active = [p for p in pods if p.spec.node_name == node.metadata.name
              and p.status.phase not in ("Succeeded", "Failed")]
    alloc = node.status.allocatable
    count = int(alloc["pods"]) - len(active)
    for key in ("cpu", "memory"):
        free = amount(alloc, key) - sum(requested(p.spec, key) for p in active)
        need = requested(template, key)
        check(need > 0, "Не настроены requests")
        count = min(count, int(free / need + 1e-8))
    return max(0, count)


def usage(sample, started=None):
    """Исключаем запоздавшие измерения, включая данные предыдущего Pod с тем же именем."""
    if not sample:
        return None, None, None
    try:
        stamp = datetime.fromisoformat(sample["timestamp"])
        age = (datetime.now(timezone.utc) - stamp).total_seconds()
        if not -5 <= age <= 60 or (started and stamp < started):
            return None, None, None
        rows = sample.get("containers", [sample])
        if not rows:
            return None, None, None
        return (*[sum(float(parse_quantity(c["usage"][key])) for c in rows)
                  for key in ("cpu", "memory")], stamp.isoformat())
    except (ValueError, KeyError, TypeError, ArithmeticError):
        return None, None, None


def percent(value, total):
    return round(100 * value / total, 2) if value is not None and total else None


def pod_usage(sample, pod):
    # A partial report would underestimate load and could trigger a scale-down.
    if not sample or {c.get("name") for c in sample.get("containers", [])} != {
            c.name for c in pod.spec.containers}:
        return None, None, None
    return usage(sample, pod.status.start_time)


class Real:
    @cached_property
    def api(self):
        if os.getenv("KUBERNETES_SERVICE_HOST"):
            cfg = k.Configuration()
            config.load_incluster_config(client_configuration=cfg)
        else:
            check(os.getenv("KUBE_CONTEXT") == "kind-kubestate",
                  "Укажите KUBE_CONTEXT=kind-kubestate или запустите внутри стенда")
            cfg = k.Configuration()
            config.load_kube_config(context="kind-kubestate", client_configuration=cfg)
            check(cfg.host.startswith("https://127.0.0.1:"), "Разрешён только локальный kind")
        cfg.retries = 0
        return k.ApiClient(cfg)

    @property
    def core(self):
        return k.CoreV1Api(self.api)

    def _app(self):
        app = k.AppsV1Api(self.api).read_namespaced_stateful_set(APP, NS, _request_timeout=TIMEOUT)
        check((app.metadata.labels or {}).get(MANAGED) == "true" and not app.metadata.deletion_timestamp,
              "Приложение не управляется платформой")
        return app

    def _pods(self, app, pods):
        # Имя может использоваться повторно. Обязательно сверяем UID владельца.
        return {p.metadata.name: p for p in pods if p.metadata.namespace == NS
                and p.metadata.name in NAMES and (p.metadata.labels or {}).get(MANAGED) == "true"
                and any(o.controller and o.kind == "StatefulSet" and o.uid == app.metadata.uid
                        for o in p.metadata.owner_references or [])}

    def _nodes(self):
        return self.core.list_node(_request_timeout=TIMEOUT).items

    def _metrics(self):
        api = k.CustomObjectsApi(self.api)
        args = ("metrics.k8s.io", "v1beta1")
        try:
            ns = api.list_cluster_custom_object(*args, "nodes", _request_timeout=TIMEOUT)
            ps = api.list_namespaced_custom_object(*args, NS, "pods", _request_timeout=TIMEOUT)
            return tuple({i["metadata"]["name"]: i for i in result["items"]} for result in (ns, ps))
        except Exception:
            # Metrics outages must not hide the rest of the topology.
            return None, None

    def _job(self):
        return optional(k.BatchV1Api(self.api).read_namespaced_job, JOB, NS)

    def snapshot(self):
        app = self._app()
        pods = self._pods(app, self.core.list_namespaced_pod(NS, _request_timeout=TIMEOUT).items)
        nm, pm = self._metrics()
        nodes, rows, stamps = [], [], []
        for n in self._nodes():
            name = n.metadata.name
            cpu, ram, stamp = usage((nm or {}).get(name))
            if worker(n) and stamp:
                stamps.append(stamp)
            alloc = n.status.allocatable
            nodes.append(dict(name=name, worker=worker(n), ready=ready(n),
                              cordoned=bool(n.spec.unschedulable),
                              cpu=percent(cpu, amount(alloc, "cpu")),
                              ram=percent(ram, amount(alloc, "memory")),
                              capacity_m=round(amount(alloc, "cpu") * 1000),
                              cpu_m=round(cpu * 1000) if cpu is not None else None,
                              ram_mib=round(ram / 2**20) if ram is not None else None))
        for name, p in sorted(pods.items()):
            start = p.status.start_time
            cpu, ram, stamp = pod_usage((pm or {}).get(name), p)
            if stamp:
                stamps.append(stamp)
            claim = "data-" + name
            pvc = optional(self.core.read_namespaced_persistent_volume_claim, claim, NS)
            pv = optional(self.core.read_persistent_volume, name)
            storage = f"{pvc.status.phase if pvc else '—'} / {pv.status.phase if pv else '—'}"
            if (storage == "Bound / Bound" and pvc.spec.volume_name == name
                    and pv.spec.claim_ref and pv.spec.claim_ref.uid == pvc.metadata.uid):
                storage = "Bound"
            rows.append(dict(name=name, uid=p.metadata.uid, node=p.spec.node_name,
                             ready=ready(p), start=start.isoformat() if start else None,
                             phase="Terminating" if p.metadata.deletion_timestamp else p.status.phase,
                             pvc=claim, pvc_uid=pvc and pvc.metadata.uid, pv=pvc and pvc.spec.volume_name,
                             storage_status=storage,
                             cpu_m=cpu * 1000 if cpu is not None else None,
                             cpu=percent(cpu, requested(p.spec, "cpu")),
                             ram=percent(ram, requested(p.spec, "memory"))))
        job = self._job()
        load = None
        if job and not any(c.type in ("Complete", "Failed") and c.status == "True"
                           for c in job.status.conditions or []):
            load = (job.metadata.annotations or {}).get("kubestate.io/target")
        return dict(replicas=app.spec.replicas, ready=sum(p["ready"] for p in rows),
                    metrics=nm is not None, metrics_time=min(stamps, default=None),
                    pods=rows, nodes=nodes, load=load)

    def data(self, pod, value=None):
        # Балансировщик мог бы ответить от другой реплики с другим PVC.
        check(pod in NAMES, "Недопустимый Pod")
        p = self.core.read_namespaced_pod(pod, NS, _request_timeout=TIMEOUT)
        check(self._pods(self._app(), [p]) and ready(p) and p.spec.node_name in WORKERS,
              "Экземпляр недоступен")
        self._volume(pod, p)
        ip = ip_address(p.status.pod_ip)
        check(ip.is_private and not ip.is_loopback and not ip.is_link_local and not p.spec.host_network,
              "Некорректный адрес Pod")
        url = f"http://{ip if ip.version == 4 else f'[{ip}]'}:8080/data"
        with requests.Session() as session:
            session.trust_env = False
            r = session.request("GET" if value is None else "POST", url, timeout=TIMEOUT,
                                json=None if value is None else {"value": value}, allow_redirects=False)
            check(r.status_code == 200, "Ошибка тестового приложения")
            result = r.json()
        check(result["pod"] == pod and result["node"] == p.spec.node_name
              and (value is None or value == result["value"])
              and result["sha256"] == hashlib.sha256(result["value"].encode()).hexdigest(),
              "Не подтверждены экземпляр или контрольная сумма")
        return result

    def _volume(self, name, pod):
        # Для новой ординали допустим зарезервированный PV без созданного PVC.
        # Для работающей реплики требуем двустороннюю привязку с совпадающим UID.
        claim = "data-" + name
        pv = self.core.read_persistent_volume(name, _request_timeout=TIMEOUT)
        pvc = optional(self.core.read_namespaced_persistent_volume_claim, claim, NS)
        spec, ref = pv.spec, pv.spec.claim_ref
        check(not pv.metadata.deletion_timestamp and spec.storage_class_name == "kubestate"
              and spec.persistent_volume_reclaim_policy == "Retain" and not spec.node_affinity
              and spec.host_path and spec.host_path.path == "/kubestate/" + name
              and ref and ref.name == claim and ref.namespace == NS and "ReadWriteOnce" in spec.access_modes
              and amount(spec.capacity, "storage") >= 128 * 2**20, "Несовместимый PV " + name)
        if not pvc and not pod:
            check(not ref.uid and pv.status.phase == "Available", "PV занят")
            return
        check(pvc and pvc.status.phase == pv.status.phase == "Bound"
              and pvc.spec.storage_class_name == "kubestate" and not pvc.metadata.deletion_timestamp
              and pvc.spec.volume_name == name and ref.uid == pvc.metadata.uid,
              "PVC не привязан к нужному тому")
        if pod:
            check(any(v.name == "data" and v.persistent_volume_claim
                      and v.persistent_volume_claim.claim_name == claim for v in pod.spec.volumes),
                  "Pod использует другой PVC")

    def _preflight(self, desired=None):
        """Общие ограничения планирования, хранения и владения для обеих операций."""
        app = self._app()
        spec = app.spec
        template = spec.template.spec
        policy = spec.persistent_volume_claim_retention_policy
        check(not policy or all(x in (None, "Retain") for x in (policy.when_scaled, policy.when_deleted)),
              "Политика не гарантирует сохранение PVC")
        check(1 <= spec.replicas <= 4 and spec.replicas == app.status.ready_replicas
              and app.status.current_revision == app.status.update_revision
              and app.status.observed_generation == app.metadata.generation, "StatefulSet не готов")
        check(template.node_selector == {WORKER: "true"} and not template.affinity
              and not template.node_name and not template.topology_spread_constraints
              and not template.tolerations and template.scheduler_name in (None, "default-scheduler")
              and not template.init_containers and not template.host_network
              and len(template.containers) == 1 and template.containers[0].image == IMAGE
              and not any(port.host_port for port in template.containers[0].ports or [])
              and [c.metadata.name for c in spec.volume_claim_templates] == ["data"]
              and spec.volume_claim_templates[0].spec.storage_class_name == "kubestate",
              "Неизвестный шаблон планирования")
        hpas = k.AutoscalingV1Api(self.api).list_namespaced_horizontal_pod_autoscaler(
            NS, _request_timeout=TIMEOUT).items
        check(not any(h.spec.scale_target_ref.name == APP for h in hpas), "Обнаружен HPA")
        all_pods = self.core.list_pod_for_all_namespaces(_request_timeout=TIMEOUT).items
        pods = self._pods(app, all_pods)
        nodes = [n for n in self._nodes() if (n.metadata.labels or {}).get(WORKER) == "true"]
        check({n.metadata.name for n in nodes} == WORKERS and all(worker(n) for n in nodes),
              "Требуются два выделенных worker-узла")
        check(set(pods) == set(NAMES[:spec.replicas]) and all(
            ready(p) and p.spec.node_name in WORKERS for p in pods.values()), "Реплики не готовы")
        nm, pm = self._metrics()
        check(nm and pm and all(pod_usage(pm.get(name), p)[2] for name, p in pods.items())
              and all(usage(nm.get(n))[2] for n in WORKERS), "Нет свежих метрик")
        for name in NAMES[:max(desired or 0, spec.replicas)]:
            self._volume(name, pods.get(name))
        slots = {n.metadata.name: capacity(n, all_pods, template) for n in nodes if eligible(n)}
        return app, pods, nodes, slots

    def scale(self, replicas):
        check(type(replicas) is int and 1 <= replicas <= 4, "Допустимо от 1 до 4 реплик")
        app, _, _, slots = self._preflight(replicas)
        check(sum(slots.values()) >= replicas - app.spec.replicas, "Недостаточно ресурсов")
        body = {"metadata": {"resourceVersion": app.metadata.resource_version},
                "spec": {"replicas": replicas}}
        k.AppsV1Api(self.api).patch_namespaced_stateful_set_scale(APP, NS, body, _request_timeout=TIMEOUT)

    def _cordon(self, node, token):
        # The resource version prevents overwriting concurrent changes to the node.
        body = {"metadata": {"resourceVersion": node.metadata.resource_version,
                             "annotations": {LOCK: token}},
                "spec": {"unschedulable": token is not None}}
        self.core.patch_node(node.metadata.name, body, _request_timeout=TIMEOUT)

    def restore(self, token):
        # Никогда не отменяем административную блокировку другого владельца.
        check(token, "Не указан идентификатор операции")
        for n in self._nodes():
            if worker(n) and (n.metadata.annotations or {}).get(LOCK) == token:
                self._cordon(n, None)

    def migrate(self, pod, target, token, progress=lambda stage: None, expected_uid=None):
        check(token and target in WORKERS and pod in NAMES, "Недопустимый перенос")
        app, pods, nodes, slots = self._preflight()
        old = pods.get(pod)
        check(old and (not expected_uid or old.metadata.uid == expected_uid), "Pod изменился")
        src = old.spec.node_name
        check(src != target and set(slots) == WORKERS and slots[target] >= 1,
              "Нет подходящего узла или недостаточно ресурсов")
        self._cordon(next(n for n in nodes if n.metadata.name == src), token)
        # Caller always restores by token, including on process restart.
        current = [n for n in self._nodes() if (n.metadata.labels or {}).get(WORKER) == "true"]
        check(len(current) == 2 and any(n.metadata.name == src and n.spec.unschedulable
              and (n.metadata.annotations or {}).get(LOCK) == token for n in current)
              and any(n.metadata.name == target and eligible(n) for n in current),
              "Изменились условия переноса")
        progress("evicting")
        # Условие по UID защищает заменивший экземпляр, если Pod уже пересоздан.
        eviction = {"apiVersion": "policy/v1", "kind": "Eviction",
                    "metadata": {"name": pod, "namespace": NS},
                    "deleteOptions": {"preconditions": {"uid": old.metadata.uid}}}
        try:
            self.core.create_namespaced_pod_eviction(pod, NS, eviction, _request_timeout=TIMEOUT)
        except ApiException as e:
            if e.status == 429:
                raise ValueError("Eviction отклонён (429). Проверьте PDB и доступность реплик") from e
            raise
        progress("waiting_for_schedule")
        deadline = time.monotonic() + 150
        scheduled = False
        while time.monotonic() < deadline:
            time.sleep(2)
            p = optional(self.core.read_namespaced_pod, pod, NS)
            if not p or p.metadata.uid == old.metadata.uid or not p.spec.node_name:
                continue
            check(p.spec.node_name == target and self._pods(app, [p]), "Неожиданное размещение Pod")
            if not scheduled:
                progress("waiting_for_ready")
                scheduled = True
            if ready(p):
                self._volume(pod, p)
                return
        raise ValueError("Таймаут переноса. Проверьте события Pod и PVC")

    def load(self, target):
        batch = k.BatchV1Api(self.api)
        job = self._job()
        if job:
            check(all((job.metadata.labels or {}).get(k) == v for k, v in JOB_LABEL.items()),
                  "Имя Job занято сторонним объектом")
            if target is None:
                batch.delete_namespaced_job(JOB, NS, body={"propagationPolicy": "Foreground",
                    "preconditions": {"uid": job.metadata.uid}}, _request_timeout=TIMEOUT)
                return
            raise ValueError("Сначала остановите предыдущую нагрузку")
        if target is None:
            return
        mode = "app" if target == "app" else "node"
        selector = {WORKER: "true"}
        if mode == "node":
            check(any(n.metadata.name == target and eligible(n) and
                      n.metadata.labels.get("kubernetes.io/hostname") == target for n in self._nodes()),
                  "Недоступный узел нагрузки")
            selector["kubernetes.io/hostname"] = target
        container = {"name": "load", "image": IMAGE, "imagePullPolicy": "IfNotPresent",
                     "command": ["python", "/app/load.py", mode],
                     "resources": {"requests": {"cpu": "50m", "memory": "32Mi"},
                                   "limits": {"cpu": "2" if mode == "node" else "300m", "memory": "96Mi"}}}
        template = {"restartPolicy": "Never", "automountServiceAccountToken": False,
                    "nodeSelector": selector, "containers": [container]}
        body = {"metadata": {"name": JOB, "labels": JOB_LABEL, "annotations": {"kubestate.io/target": target}},
                "spec": {"backoffLimit": 0, "activeDeadlineSeconds": 180, "ttlSecondsAfterFinished": 5,
                         "template": {"metadata": {"labels": JOB_LABEL}, "spec": template}}}
        batch.create_namespaced_job(NS, body, _request_timeout=TIMEOUT)
