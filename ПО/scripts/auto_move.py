"""Опыт с нагрузкой на узел. Порог задаётся по измеренному фону стенда."""

import sys
import time
from experiment import api, command, wait


def run(high):
    s = wait(2)
    if (
        s["mode"] != "REAL"
        or s["load"]
        or s["migration"]["enabled"]
        or s["scaling"]["enabled"]
    ):
        raise RuntimeError("Нужен свободный стенд REAL")
    pod = s["pods"][0]
    source = pod["node"]
    if any(n["cpu"] >= high for n in s["nodes"] if n["worker"]):
        raise RuntimeError("Порог должен превышать фоновое потребление")
    ids = {e["id"] for e in api("events?kind=migrate")}
    command("load", dict(target=source))
    try:
        command(
            "migration",
            dict(enabled=True, samples=2, high=high, target=high, cooldown=120),
            "PUT",
        )
        for _ in range(60):
            time.sleep(3)
            state = api("cluster")
            events = [e for e in api("events?kind=migrate") if e["id"] not in ids]
            if events and not state["busy"]:
                event = events[0]
                print(event["reason"], event["status"], event["error"])
                assert event["source"] == "auto" and event["after"]["verified"]
                assert event["before"]["node"] == source
                return
        raise TimeoutError(state["decision"])
    finally:
        for _ in range(60):
            if not api("cluster")["busy"]:
                command("migration", s["migration"], "PUT")
                command("load", dict(target=None))
                break
            time.sleep(3)


if __name__ == "__main__":
    run(int(sys.argv[1]))
