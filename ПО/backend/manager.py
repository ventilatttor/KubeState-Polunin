"""Координация операций, запись этапов и восстановление после остановки процесса."""

from datetime import datetime
from pydantic import ValidationError
import logging
from threading import Lock, Thread, Event
import time
from uuid import uuid4

from .history import History, now
from .policies import Scaling, Migration, Rules, average, candidates, complete, can_move
from .settings import stand


class Conflict(Exception):
    pass


def message(exc):
    if type(exc) is ValueError:
        return str(exc)
    if getattr(exc, "status", None):
        return f"Kubernetes API · HTTP {exc.status}"
    return f"Ошибка подключения или выполнения ({type(exc).__name__})"


def pod_info(s, name):
    for p in s["pods"]:
        if p["name"] == name and p["ready"] and p["storage_status"] == "Bound":
            return p
    raise ValueError("Pod или его том не готов")


class Manager:
    def __init__(self, adapter, path, mode, interval):
        self.adapter = adapter
        self.store = History(path, mode)
        saved = self.store.policies()
        self.scaling = Scaling(**saved.get("scaling", {}))
        self.warning = None
        try:
            self.migration = Migration(**saved.get("migration", {}))
        except ValidationError:
            # Старая версия разрешала пересечение порогов. Журнал и исходную
            # настройку сохраняем, но не запускаем перенос до корректировки.
            self.migration = Migration()
            self.warning = "Старая политика миграции несовместима. Автомиграция отключена. Проверьте и сохраните пороги."
        self.interval = interval
        self.rules = Rules()
        self.gate = Lock()
        self.revision = 0
        self.stop = Event()
        self.decision = "Инициализация"
        self.last = {}
        self.pending = self.store.query(status="running")
        for kind in ("scale", "migrate"):
            events = [e for e in self.store.query(kind=kind) if self.changed(e)]
            if events:
                self.last[kind] = datetime.fromisoformat(
                    events[0].get("end", events[0]["time"])
                )
        self.state = self.offline("Подключение к стенду")

    def policies(self):
        return dict(
            scaling=self.scaling.model_dump(), migration=self.migration.model_dump()
        )

    def offline(self, error):
        return dict(
            api=False,
            time=now().isoformat(),
            error=error,
            replicas=0,
            ready=0,
            metrics=False,
            nodes=[],
            pods=[],
            load=None,
        )

    def cluster(self):
        return dict(
            self.state,
            namespace=stand.namespace,
            workload=stand.workload,
            warning=self.warning,
            migration_remaining=self.remaining("migrate"),
            scale_remaining=self.remaining("scale"),
            **self.policies(),
            decision=self.decision,
            mode=self.store.mode,
            busy=self.gate.locked() or bool(self.pending),
            interval=self.interval,
        )

    def refresh(self):
        try:
            s = dict(
                self.adapter.snapshot(), api=True, error=None, time=now().isoformat()
            )
        except Exception as exc:
            s = self.offline(message(exc))
        self.state = s
        return s

    def recover(self):
        # Повторное выселение небезопасно. Восстанавливаем планирование
        # только на узлах, помеченных идентификатором прерванной операции.
        while self.pending:
            event = self.pending[0]
            if event["kind"] == "migrate":
                self.adapter.restore(event["id"])
            event.update(
                status="failed",
                error=event.get("error") or "Прервано перезапуском",
                end=now().isoformat(),
                stage="failed",
            )
            self.store.record(event)
            self.pending.pop(0)

    @staticmethod
    def changed(event):
        """Отказ на предварительной проверке не меняет момент последнего действия."""
        stages = {s["stage"] for s in event.get("steps", [])}
        if event["kind"] == "migrate":
            return event["status"] == "success" or bool(
                stages & {"waiting_for_schedule", "waiting_for_ready", "verifying"}
            )
        return (
            event["kind"] == "scale"
            and "waiting_for_ready" in stages
            and event.get("target") != event.get("before", {}).get("replicas")
        )

    def remaining(self, kind):
        if kind not in self.last:
            return 0
        policy = self.scaling if kind == "scale" else self.migration
        return max(0, policy.cooldown - int((now() - self.last[kind]).total_seconds()))

    def tick(self):
        if self.pending:
            self.recover()
        revision = self.revision
        s = self.refresh()
        self.store.sample(
            dict(
                time=s["time"],
                cpu=average(s, "cpu"),
                ram=average(s, "ram"),
                replicas=s["replicas"] if s["api"] else None,
            )
        )
        # Ручная команда могла изменить политику во время сетевого опроса.
        # Решение и постановка в очередь должны использовать одну версию.
        if not self.gate.acquire(False):
            return
        try:
            if self.pending or revision != self.revision:
                self.gate.release()
                return
            command, reason = self.decide(s)
        except Exception:
            self.gate.release()
            raise
        if command:
            self.enqueue(*command, source="auto", reason=reason)
        else:
            self.gate.release()

    def decide(self, s):
        command, reason = self.rules.evaluate(
            s, self.scaling, self.migration, self.remaining
        )
        pauses = [
            f"{k} {self.remaining(k)} с"
            for k in ("scale", "migrate")
            if self.remaining(k)
        ]
        self.decision = " · ".join([reason, *pauses])
        return command, reason

    def loop(self):
        due = 0
        while not self.stop.is_set():
            try:
                if time.monotonic() >= due:
                    due = time.monotonic() + self.interval
                    self.tick()
                else:
                    self.refresh()
            except Exception as exc:
                self.decision = (
                    "Восстановление блокировки · " if self.pending else ""
                ) + message(exc)
                logging.warning(self.decision)
            self.stop.wait(4)

    def submit(self, kind, args, source="manual", reason="Команда администратора"):
        if self.pending or not self.gate.acquire(False):
            raise Conflict("Уже выполняется операция или восстановление")
        return self.enqueue(kind, args, source, reason)

    def enqueue(self, kind, args, source, reason):
        """Передаём занятую блокировку исполнителю до сохранения результата."""
        try:
            self.revision += 1
            event = dict(
                id=str(uuid4()),
                time=now().isoformat(),
                kind=kind,
                status="running",
                mode=self.store.mode,
                stage="queued",
                source=source,
                reason=reason,
                object=args.get("pod", stand.workload),
                before={},
                after={},
                error=None,
                target=args.get("target", args.get("replicas")),
                seconds=None,
                steps=[],
            )
            self.store.record(event)
            Thread(target=self.execute, args=(event, args), daemon=True).start()
            return dict(operation_id=event["id"])
        except Exception:
            self.gate.release()
            raise

    def execute(self, e, args):
        started = time.monotonic()

        def stage(name):
            e.update(stage=name)
            e["steps"].append(dict(stage=name, time=now().isoformat()))
            self.store.record(e)

        try:
            stage("preflight")
            self.perform(e, args, stage)
            e["status"] = "success"
        except Exception as exc:
            e.update(status="failed", error=message(exc))
        finally:
            try:
                # Запись на PVC не меняет размещение. Сохраняем обе серии
                # измерений, в том числе при отказе предварительной проверки.
                if self.changed(e):
                    self.last[e["kind"]] = now()
                    self.rules.clear()
                elif e["kind"] == "load" and e["status"] == "success":
                    self.rules.clear()
                e.update(
                    end=now().isoformat(), seconds=round(time.monotonic() - started, 3)
                )
                if e.get("restore_pending"):
                    e["status"] = "running"
                    stage("restoring")
                    self.pending.append(e)
                else:
                    stage(e["status"])
                self.decision = e["error"] or e["reason"]
                self.refresh()
            finally:
                self.gate.release()

    def perform(self, e, a, stage):
        kind = e["kind"]
        api = self.adapter
        if kind in ("policy", "reset"):
            e["before"] = self.policies()
            scaling, migration = self.scaling, self.migration
            if kind == "reset":
                scaling, migration = Scaling(), Migration()
            elif a["name"] == "scaling":
                scaling = a["value"]
            else:
                migration = a["value"]
            e["after"] = dict(
                scaling=scaling.model_dump(), migration=migration.model_dump()
            )
            # Публикуем настройки только после успешной транзакции.
            self.store.policies(e["after"])
            self.scaling, self.migration = scaling, migration
            if kind == "reset" or a["name"] == "migration":
                self.warning = None
            if kind == "reset":
                self.rules.clear()
            elif e["before"][a["name"]] != e["after"][a["name"]]:
                self.rules.clear(a["name"])
            if kind == "policy":
                return
            api.load(None)
            a = {"replicas": 2}
        if kind == "load":
            e["before"] = dict(load=self.state["load"])
            api.load(a["target"])
            e["after"] = dict(load=a["target"])
            return
        if kind == "write":
            data = api.data(a["pod"], a["value"])
            if data != api.data(a["pod"]):
                raise ValueError("Запись не подтверждена")
            e["after"] = data
            return
        s = api.snapshot()
        if kind in ("scale", "reset"):
            desired = a["replicas"]
            if e["source"] == "auto" and not self.scaling.enabled:
                raise ValueError("Автоматическое масштабирование отключено")
            e["before"]["replicas"] = s["replicas"]
            if not self.scaling.min <= desired <= self.scaling.max:
                raise ValueError("Число реплик вне границ политики")
            if desired != s["replicas"]:
                if not complete(s):
                    raise ValueError("Нет свежих метрик или готовых реплик")
                api.scale(desired)
            stage("waiting_for_ready")
            # Подтверждение записи scale означает лишь принятие запроса.
            # При уменьшении ждём также исчезновения завершающихся Pod.
            deadline = time.monotonic() + 150
            while time.monotonic() < deadline:
                actual = api.snapshot()
                if len(actual["pods"]) == actual["ready"] == actual[
                    "replicas"
                ] == desired and all(
                    p["storage_status"] == "Bound" for p in actual["pods"]
                ):
                    e["after"]["replicas"] = desired
                    return
                time.sleep(2)
            raise ValueError("Таймаут масштабирования. Проверьте Pod и PVC")
        pod, target = a["pod"], a["target"]
        old = pod_info(s, pod)
        # Перечитываем состояние непосредственно перед выселением. Для
        # ручной команды превышение CPU источника не требуется.
        if e["source"] == "auto" and not can_move(s, old, target, self.migration):
            raise ValueError(
                "Нагрузка изменилась. Условия автоматического переноса не выполнены"
            )
        if self.remaining("migrate"):
            raise ValueError(f"До следующего переноса {self.remaining('migrate')} с")
        if not complete(s) or candidates(s, old["node"], self.migration.target) != [
            target
        ]:
            raise ValueError("Проверьте метрики, готовность и загрузку целевого узла")
        if a.get("uid", old["uid"]) != old["uid"]:
            raise ValueError("Состав Pod изменился")
        before = e["before"] = {**old, **api.data(pod)}
        self.store.record(e)
        try:
            api.migrate(pod, target, e["id"], progress=stage, expected_uid=old["uid"])
            stage("verifying")
            # Тот же порядковый номер не доказывает непрерывность хранения.
            # Нужны новый UID Pod и прежняя привязка файла к тому.
            new = pod_info(api.snapshot(), pod)
            after = e["after"] = {**new, **api.data(pod)}
            if (
                before["uid"] == after["uid"]
                or after["node"] != target
                or any(
                    before[k] != after[k] for k in ("pvc_uid", "pv", "value", "sha256")
                )
            ):
                raise ValueError("Проверка размещения, тома или данных не пройдена")
            after["verified"] = True
        finally:
            try:
                api.restore(e["id"])
            except Exception:
                e["restore_pending"] = True
                raise ValueError(
                    "Не удалось снять cordon. Повтор восстановления при следующем цикле"
                )
