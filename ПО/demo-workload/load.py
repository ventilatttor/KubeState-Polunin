"""Время и параллелизм ограничены также внутри контейнера Job."""
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from multiprocessing import Process
from urllib.request import urlopen


def compute(end):
    # Отдельные процессы позволяют создать нагрузку на два ядра в пределах Job.
    while time.monotonic() < end:
        sum(i*i for i in range(5000))


def request(end):
    while time.monotonic() < end:
        try:
            # Новый TCP-сеанс позволяет Service выбрать другую реплику.
            with urlopen("http://ledger-http:8080/burn", timeout=2) as response:
                response.read()
        except OSError:
            time.sleep(0.15)


if __name__ == "__main__":
    deadline = time.monotonic() + 180
    if sys.argv[1:] == ["node"]:
        workers = [Process(target=compute, args=(deadline,)) for _ in range(2)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()
    elif sys.argv[1:] == ["app"]:
        with ThreadPoolExecutor(5) as pool:
            list(pool.map(request, [deadline] * 5))
    else:
        sys.exit("app | node")
