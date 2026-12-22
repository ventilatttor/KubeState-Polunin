"""Проверка политик и принятие решений по последовательным снимкам кластера."""

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Policy(Input):
    enabled: bool = False
    high: int = Field(75, ge=0, le=100)
    samples: int = Field(2, ge=1, le=10)
    cooldown: int = Field(60, ge=1, le=3600)


class Scaling(Policy):
    low: int = Field(25, ge=0, le=100)
    min: int = Field(1, ge=1, le=4)
    max: int = Field(4, ge=1, le=4)

    @model_validator(mode="after")
    def ordered(self):
        if self.min > self.max or self.low >= self.high:
            raise ValueError("Проверьте границы и пороги")
        return self


class Migration(Policy):
    target: int = Field(55, ge=0, le=100)

    @model_validator(mode="after")
    def ordered(self):
        # Источник должен строго превышать high, цель может быть равна high.
        if self.target > self.high:
            raise ValueError("Предел CPU цели не должен превышать порог источника")
        return self


def average(s, key):
    """Пропуск любой реплики оставляет пробел на графике и исключает ложное снижение."""
    values = [p[key] for p in s["pods"]]
    if values and None not in values:
        return round(sum(values) / len(values), 2)


def complete(s):
    return (
        s["metrics"]
        and len(s["pods"]) == s["ready"] == s["replicas"]
        and all(p["ready"] and p["cpu"] is not None for p in s["pods"])
    )


def candidates(s, source, limit):
    return [
        n["name"]
        for n in s["nodes"]
        if n["worker"]
        and n["ready"]
        and not n["cordoned"]
        and n["name"] != source
        and n["cpu"] is not None
        and n["cpu"] <= limit
    ]


def can_move(s, pod, target, policy):
    """Проверяем запас CPU с учётом переносимой нагрузки в миллиядрах."""
    nodes = {
        n["name"]: n
        for n in s["nodes"]
        if n["worker"] and n["ready"] and not n["cordoned"] and n["cpu"] is not None
    }
    src, dst = nodes.get(pod["node"]), nodes.get(target)
    if not src or not dst or not policy.enabled or src["cpu"] <= policy.high:
        return False
    if dst["cpu"] > policy.target or dst["cpu"] >= src["cpu"]:
        return False
    if not dst.get("capacity_m") or pod.get("cpu_m") is None:
        return False
    # Не переносим перегрузку вместе с Pod на второй узел.
    projected = (
        dst["cpu"] + 100 * (pod["cpu_m"] + pod.get("overhead_m", 0)) / dst["capacity_m"]
    )
    return projected <= policy.high


class Rules:
    def __init__(self):
        self.last = None
        self.counts = {}

    def clear(self, policy=None):
        # Числовой ключ — направление масштабирования, строковый — имя узла.
        self.counts = {
            k: v
            for k, v in self.counts.items()
            if policy and (isinstance(k, int) != (policy == "scaling"))
        }

    def evaluate(self, s, scale, move, remaining):
        if not complete(s) or not s.get("metrics_time"):
            self.counts.clear()
            return None, "Ожидание готовности Pod и свежих метрик"
        if self.last == s["metrics_time"]:
            # Контроллер иногда опрашивает API чаще обновления Metrics Server.
            return None, "Ожидание новой выборки"
        self.last = s["metrics_time"]
        # Границы политики действуют и при нейтральной загрузке. Сразу
        # запрашиваем ближайшее разрешённое значение, минуя запрещённые шаги.
        bounded = max(scale.min, min(scale.max, s["replicas"]))
        if scale.enabled and bounded != s["replicas"]:
            self.clear()
            reason = (
                f"Вне диапазона {scale.min}–{scale.max} · требуется {bounded} репл."
            )
            if remaining("scale"):
                return None, reason
            return ("scale", dict(replicas=bounded)), reason
        active = {}
        message = "Нагрузка в пределах порогов"
        for n in s["nodes"]:
            if not (
                move.enabled
                and n["worker"]
                and n["ready"]
                and not n["cordoned"]
                and n["cpu"] is not None
                and n["cpu"] > move.high
            ):
                continue
            pods = [p for p in s["pods"] if p["node"] == n["name"]]
            if not pods:
                continue
            key = n["name"]
            active[key] = self.counts.get(key, 0) + 1
            targets = candidates(s, key, move.target)
            message = f"CPU {key} {n['cpu']}% · выборок {active[key]}/{move.samples}"
            if active[key] >= move.samples and not remaining("migrate"):
                pod = next(
                    (
                        p
                        for p in pods
                        if len(targets) == 1 and can_move(s, p, targets[0], move)
                    ),
                    None,
                )
                if pod:
                    return (
                        "migrate",
                        dict(pod=pod["name"], target=targets[0], uid=pod["uid"]),
                    ), message
                message = "Нет подходящего узла для переноса с запасом CPU"
        cpu = average(s, "cpu")
        step = 1 if cpu > scale.high else -1 if cpu < scale.low else 0
        desired = s["replicas"] + step
        if (
            scale.enabled
            and step
            and not scale.min <= desired <= scale.max
            and not active
        ):
            message = f"CPU Pod {cpu}% · достигнута граница {s['replicas']} репл."
        if scale.enabled and step and scale.min <= desired <= scale.max:
            active[step] = self.counts.get(step, 0) + 1
            message = f"CPU Pod {cpu}% · выборок {active[step]}/{scale.samples}"
            if active[step] >= scale.samples and not remaining("scale"):
                return ("scale", dict(replicas=desired)), message
        self.counts = active
        if not (move.enabled or scale.enabled):
            message = "Автоматические действия отключены"
        return None, message
