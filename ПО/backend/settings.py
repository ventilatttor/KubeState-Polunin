"""Доверенная конфигурация стенда. Браузер не может менять область управления."""

import tomllib
from pathlib import Path
from typing import Annotated
from pydantic import BaseModel, ConfigDict, Field, model_validator

Name = Annotated[str, Field(pattern=r"^[a-z]([a-z0-9-]*[a-z0-9])?$", max_length=53)]


class Stand(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    namespace: Name
    workload: Name
    workers: tuple[Name, Name]
    interval: int = Field(ge=4, le=300)

    @model_validator(mode="after")
    def unique_workers(self):
        if len(set(self.workers)) != 2 or "app" in self.workers:
            raise ValueError("Укажите два разных рабочих узла. Имя app зарезервировано")
        return self


with Path(__file__).with_name("stand.toml").open("rb") as stream:
    stand = Stand(**tomllib.load(stream))

NAMES = [f"{stand.workload}-{i}" for i in range(4)]
