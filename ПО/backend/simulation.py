"""Изолированная модель стенда. Не импортирует клиент Kubernetes."""

from datetime import datetime, timezone
from hashlib import sha256
from threading import RLock
import time
from uuid import uuid4
from .settings import stand, NAMES


def now():
    return datetime.now(timezone.utc).isoformat()


class Simulation:
    def __init__(self):
        self.lock = RLock()
        self.workers = stand.workers
        self.pods = {}
        self.files = {}
        self.claims = {}
        self.load(None)
        self.scale(2)

    def scale(self, replicas):
        with self.lock:
            for i, name in enumerate(NAMES):
                if i >= replicas:
                    self.pods.pop(name, None)
                elif name not in self.pods:
                    self.files.setdefault(name, "")
                    self.pods[name] = dict(
                        name=name,
                        uid=str(uuid4()),
                        node=self.workers[i % 2],
                        ready=True,
                        phase="Running",
                        start=now(),
                        pvc="data-" + name,
                        pvc_uid=self.claims.setdefault(name, str(uuid4())),
                        pv=name,
                        storage_status="Bound",
                    )

    def snapshot(self):
        with self.lock:
            target = self.target if time.monotonic() < self.deadline else None
            pods = [
                dict(
                    p,
                    cpu=12 + (300 / len(self.pods) if target == "app" else 0),
                    # Одна реплика запрашивает 100 mCPU, как в манифесте.
                    cpu_m=12 + (300 / len(self.pods) if target == "app" else 0),
                    overhead_m=108,
                    ram=38,
                )
                for p in self.pods.values()
            ]
            nodes = []
            for name in ["kubestate-control-plane", *self.workers]:
                count = sum(p["node"] == name for p in pods)
                cpu = (
                    9
                    + count * 3
                    + (78 if target == name else 0)
                    + (300 * count / len(pods) / 40 if target == "app" else 0)
                )
                ram = 24 + count * 6
                nodes.append(
                    dict(
                        name=name,
                        worker=name in self.workers,
                        ready=True,
                        cordoned=False,
                        cpu=cpu,
                        ram=ram,
                        cpu_m=cpu * 40,
                        capacity_m=4000,
                        ram_mib=round(ram * 40.96),
                    )
                )
            return dict(
                replicas=len(pods),
                ready=len(pods),
                nodes=nodes,
                pods=pods,
                load=target,
                metrics=True,
                metrics_time=now(),
            )

    def load(self, target):
        if target not in [None, "app", *self.workers]:
            raise ValueError("Узел не входит в стенд")
        with self.lock:
            self.target = target
            self.deadline = time.monotonic() + 180

    def data(self, pod, value=None):
        with self.lock:
            if pod not in self.pods:
                raise ValueError("Pod отсутствует")
            if value is not None:
                self.files[pod] = value
            value = self.files[pod]
            return dict(
                value=value,
                sha256=sha256(value.encode()).hexdigest(),
                pod=pod,
                node=self.pods[pod]["node"],
            )

    def migrate(self, pod, target, token, progress, expected_uid):
        progress("evicting")
        with self.lock:
            p = self.pods[pod]
            if (
                p["uid"] != expected_uid
                or target not in self.workers
                or target == p["node"]
            ):
                raise ValueError("Размещение изменилось")
            p.update(ready=False, phase="Pending")
        progress("waiting_for_schedule")
        time.sleep(0.6)
        with self.lock:
            p.update(node=target, uid=str(uuid4()), start=now())
        progress("waiting_for_ready")
        time.sleep(0.6)
        with self.lock:
            p.update(ready=True, phase="Running")

    def restore(self, token):
        pass
