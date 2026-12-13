"""Select qualified local builds and send requests to a local Ollama runtime."""

from __future__ import annotations

import ctypes
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from time import monotonic
from typing import Annotated, Literal, cast
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from pydantic import BaseModel, ConfigDict, Field

from .model_assistance import StructuredModelRequest


class _LocalOnly(HTTPRedirectHandler):
    def http_error_302(
        self, req: Request, fp: object, code: int, msg: str, headers: object
    ) -> None:
        raise OSError("Local runtime redirected the request")

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


class Ollama:
    def __init__(self, origin: str) -> None:
        url = urlsplit(origin)
        if (
            url.scheme != "http"
            or url.hostname not in {"127.0.0.1", "::1", "host.docker.internal"}
            or url.path not in {"", "/"}
            or url.query
            or url.fragment
            or url.username
            or url.password
        ):
            raise ValueError("Ollama must use a loopback or Docker host HTTP address.")
        self.origin = origin.rstrip("/")
        self.opener = build_opener(ProxyHandler({}), _LocalOnly())

    def request(
        self, path: str, body: dict[str, object] | None = None, *, timeout: int = 3
    ) -> dict[str, object]:
        request = Request(
            self.origin + path,
            data=None if body is None else json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with closing(self.opener.open(request, timeout=timeout)) as response:
            output = json.loads(response.read(1_000_001))
        if not isinstance(output, dict):
            raise ValueError("Invalid local runtime notification.")
        return output

    def installed(self) -> dict[str, str]:
        rows = cast(list[dict[str, object]], self.request("/api/tags")["models"])
        return {
            str(row["name"]): str(row["digest"])
            for row in rows
            if not row.get("remote_host")
            and not str(row["name"]).endswith("-cloud")
            and not str(row["name"]).endswith(":cloud")
        }


@dataclass(frozen=True, slots=True)
class OllamaModel:
    client: Ollama
    name: str
    digest: str

    def generate(self, request: StructuredModelRequest) -> object:
        if self.client.installed().get(self.name) != self.digest:
            raise ValueError("The installed model build changed.")
        response = self.client.request(
            "/api/chat",
            {
                "model": self.name,
                "stream": False,
                "think": False,
                "format": request.output_schema,
                "keep_alive": "2m",
                "options": {"temperature": 0, "seed": 42, "num_ctx": 4096, "num_predict": 240},
                "messages": [
                    {"role": "system", "content": request.instructions},
                    {"role": "user", "content": json.dumps(request.context, ensure_ascii=False)},
                ],
            },
            timeout=120,
        )
        if response.get("done_reason") != "stop":
            raise ValueError("Local model did not complete the draft.")
        message = cast(dict[str, str], response["message"])
        return json.loads(message["content"])


class QualifiedModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,119}$")
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    minimum_ram_mib: int = Field(ge=512)
    minimum_gpu_mib: int | None = Field(default=None, ge=512)
    qualification: str = Field(min_length=1, max_length=300)


class ModelPreference(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["auto", "manual", "off"]
    name: Annotated[str, Field(max_length=120)] = ""


def available_ram_mib() -> int | None:
    if sys.platform == "win32":
        data = (ctypes.c_ulonglong * 8)()
        data[0] = ctypes.sizeof(data)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(data)):
            return int(data[2] // (1024 * 1024))
        return None
    try:
        row = next(
            line
            for line in Path("/proc/meminfo").read_text().splitlines()
            if line.startswith("MemAvailable:")
        )
        available = int(row.split()[1]) // 1024
    except (OSError, StopIteration, ValueError):
        return None
    try:
        limit = Path("/sys/fs/cgroup/memory.max").read_text().strip()
        used = int(Path("/sys/fs/cgroup/memory.current").read_text())
        if limit != "max":
            available = min(available, max(0, (int(limit) - used) // (1024 * 1024)))
    except FileNotFoundError:
        pass
    except (OSError, ValueError):
        return None
    return available


def available_gpu_mib() -> int | None:
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=2,
            check=True,
        )
        return max(int(row) for row in result.stdout.splitlines())
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


class LocalModels:
    def __init__(
        self, client: Ollama, database: Path, qualified: tuple[QualifiedModel, ...]
    ) -> None:
        self.client, self.database, self.qualified = client, database, qualified
        self.lock = Lock()
        self.probes: dict[str, tuple[float, float | None]] = {}
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS local_model_preferences "
                "(user_id TEXT PRIMARY KEY, mode TEXT NOT NULL, model_name TEXT NOT NULL)"
            )

    @classmethod
    def from_environment(cls, directory: Path) -> LocalModels | None:
        manifest = os.environ.get("MADD_LOCAL_MODEL_MANIFEST")
        if manifest is None and os.environ.get("MADD_LOCAL_MODELS") != "1":
            return None
        rows = json.loads(Path(manifest).read_text(encoding="utf-8")) if manifest else []
        if not isinstance(rows, list):
            raise ValueError("Local model qualification manifest must be a list.")
        qualified = tuple(QualifiedModel.model_validate(row) for row in rows)
        if len({row.name for row in qualified}) != len(qualified):
            raise ValueError("Local model qualification manifest contains duplicate model names.")
        origin = os.environ.get("MADD_OLLAMA_ORIGIN", "http://127.0.0.1:11434")
        return cls(Ollama(origin), directory / "local-models.sqlite3", qualified)

    def preference(self, user_id: str) -> ModelPreference:
        with closing(sqlite3.connect(self.database)) as connection:
            row = connection.execute(
                "SELECT mode, model_name FROM local_model_preferences WHERE user_id = ?", (user_id,)
            ).fetchone()
        return ModelPreference(mode=row[0], name=row[1]) if row else ModelPreference(mode="auto")

    def save(self, user_id: str, preference: ModelPreference) -> None:
        if preference.mode == "manual" and preference.name not in {
            row.name for row in self.qualified
        }:
            raise ValueError("Choose a qualified model.")
        if preference.mode != "manual" and preference.name:
            raise ValueError("Only a manual selection can name a model.")
        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.execute(
                "INSERT INTO local_model_preferences VALUES (?, ?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET mode=excluded.mode, model_name=excluded.model_name",
                (user_id, preference.mode, preference.name),
            )

    def _compatible(self) -> tuple[QualifiedModel, ...]:
        installed = self.client.installed()
        ram = available_ram_mib()
        gpu = available_gpu_mib() if any(row.minimum_gpu_mib for row in self.qualified) else None
        resident: set[str] = set()
        if (
            ram is not None
            and ram >= 768
            and any(
                ram < row.minimum_ram_mib and installed.get(row.name) == row.digest
                for row in self.qualified
            )
        ):
            try:
                active = cast(list[dict[str, object]], self.client.request("/api/ps")["models"])
                resident = {
                    str(model["name"])
                    for model in active
                    if model.get("context_length") == 4096
                    and installed.get(str(model["name"])) == model.get("digest")
                }
            except (OSError, ValueError, KeyError, TypeError):
                pass
        return tuple(
            row
            for row in self.qualified
            if installed.get(row.name) == row.digest
            and (
                (ram is not None and ram >= row.minimum_ram_mib)
                or row.name in resident
                or (
                    row.minimum_gpu_mib is not None
                    and gpu is not None
                    and gpu >= row.minimum_gpu_mib
                )
            )
        )

    def _probe(self, model: OllamaModel) -> float | None:
        with self.lock:
            cached = self.probes.get(model.digest)
            if cached is not None and monotonic() - cached[0] < 300:
                return cached[1]
            started = monotonic()
            try:
                result = model.client.request(
                    "/api/chat",
                    {
                        "model": model.name,
                        "stream": False,
                        "think": False,
                        "keep_alive": 0,
                        "format": {
                            "type": "object",
                            "properties": {"source": {"type": "string"}},
                            "required": ["source"],
                        },
                        "options": {"num_ctx": 4096, "num_predict": 32, "temperature": 0},
                        "messages": [
                            {
                                "role": "user",
                                "content": "A1: Net revenue was 20 USD million. B2: The deal closed in June. Return the net revenue source ID in source.",
                            }
                        ],
                    },
                    timeout=20,
                )
                message = cast(dict[str, str], result["message"])
                elapsed = round(monotonic() - started, 2)
                seconds = elapsed if json.loads(message["content"]) == {"source": "A1"} else None
            except (OSError, ValueError, KeyError, TypeError):
                seconds = None
            self.probes[model.digest] = (monotonic(), seconds)
            return seconds

    def resolve(
        self, user_id: str, *, probe: bool = False
    ) -> tuple[OllamaModel | None, dict[str, object]]:
        preference = self.preference(user_id)
        snapshot: dict[str, object] = {
            "mode": preference.mode,
            "name": preference.name,
            "models": [],
            "selected": None,
            "reason": "No model build has qualified for cited answers.",
        }
        if not self.qualified:
            return None, snapshot
        try:
            candidates = self._compatible()
        except (OSError, ValueError, KeyError, TypeError):
            snapshot["reason"] = "The local Ollama runtime is unavailable."
            return None, snapshot
        snapshot["models"] = [{"name": row.name, "digest": row.digest} for row in candidates]
        if preference.mode == "off":
            snapshot["reason"] = "Answer drafting is off."
            return None, snapshot
        snapshot["reason"] = "No selected qualified build is installed and fits available memory."
        for row in candidates:
            if preference.mode == "manual" and row.name != preference.name:
                continue
            model = OllamaModel(self.client, row.name, row.digest)
            cached = self.probes.get(row.digest)
            current = cached if cached and monotonic() - cached[0] < 300 else None
            seconds = self._probe(model) if probe else current[1] if current else None
            if (probe or current is not None) and seconds is None:
                snapshot["reason"] = "The selected build failed the local readiness prompt."
                continue
            snapshot.update(
                selected=row.name,
                digest=row.digest,
                probe_seconds=seconds,
                reason=f"{row.qualification}. Exact build matches and available memory fits.",
            )
            return model, snapshot
        return None, snapshot
