# KubeState Manager

Панель управления приложением ledger в локальном кластере Kubernetes. Поддерживает масштабирование от одной до четырёх реплик, перенос между узлами и проверку сохранности данных.

## Подготовка в Windows

Команды выполняются из папки ПО в PowerShell 7.3 или новее. Для первичной установки зависимостей нужны интернет, Python 3.13 и Node.js 24.

```powershell
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r backend/requirements.txt
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend run build
```

## Симуляция

Откройте `2-Simulation.cmd`. Панель доступна по адресу http://127.0.0.1:8017. После подготовки симулятор работает без сети и Docker.

## Кластер Kubernetes

Установите Docker Desktop с WSL 2 и Linux-контейнерами, kind и kubectl. Запустите Docker Desktop и убедитесь, что выбран локальный контекст desktop-linux. Для создания стенда нужен доступ к сети.

```powershell
./scripts/stand.ps1 up
./scripts/check.ps1
```

На подготовленном компьютере откройте `1-Kubernetes.cmd`. Панель доступна по адресу http://127.0.0.1:8000. Конфигурация кластера хранится в `%LOCALAPPDATA%/KubeState`. Для завершения локального сеанса нажмите Ctrl+C в окне запуска. Кластер останется на компьютере.

## Контрольный пример

В папке docs находятся исходные данные для анализа результатов из раздела 5.3 пояснительной записки. Сценарии experiment.py, auto_move.py и check-pdb.ps1 изменяют состояние учебного стенда. Последовательность выполнения приведена в разделе 5.3.
