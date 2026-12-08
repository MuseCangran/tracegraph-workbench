"""Load official output tables once per file revision; never build an index on a read."""
from dataclasses import dataclass
from functools import cached_property
import hashlib
import json
import os
from pathlib import Path
from threading import Lock
from string import Template

import pandas as pd
import yaml
from dotenv import dotenv_values

TABLES = ("documents", "text_units", "entities", "relationships", "communities", "community_reports")


class IndexUnavailable(ValueError):
    pass


def records(frame):
    return json.loads(frame.to_json(orient="records", date_format="iso"))


@dataclass(frozen=True)
class Snapshot:
    revision: str
    tables: dict[str, pd.DataFrame]
    synthetic: bool

    @cached_property
    def units(self):
        return {row["id"]: row for row in records(self.tables["text_units"])}

    @cached_property
    def documents(self):
        return {row["id"]: row for row in records(self.tables["documents"])}

    def source(self, unit_id):
        unit = self.units[unit_id]
        return {**unit, "document": self.documents.get(unit["document_id"]),
                "index_version": self.revision}

    def graph(self):
        entities = records(self.tables["entities"])
        titles = {e["title"]: e["id"] for e in entities}
        def evidence(unit_ids):
            values = []
            for unit_id in unit_ids or []:
                unit = self.source(unit_id)
                doc = unit["document"] or {}
                values.append({"evidence_text": unit["text"], "source_path": doc.get("title", unit["document_id"]),
                    "source_locator": "官方文本块 " + str(unit.get("human_readable_id", unit_id)),
                    "document_id": unit["document_id"], "text_unit_id": unit_id})
            return values
        nodes = [{**e, "type": e.get("type") or "UNKNOWN", "description": e.get("description") or "",
                  "degree": e.get("degree") or 0, "frequency": e.get("frequency") or 0,
                  "evidence": evidence(e.get("text_unit_ids"))} for e in entities]
        edges = [{**e, "source": titles[e["source"]], "target": titles[e["target"]],
                  "evidence": evidence(e.get("text_unit_ids"))} for e in records(self.tables["relationships"])]
        return {"workspace": "official-graphrag", "label": "GraphRAG 官方索引", "source": "official",
                "synthetic": self.synthetic, "endpoint_kind": "id", "revision": self.revision,
                "nodes": nodes, "edges": edges, "communities": records(self.tables["communities"]),
                "metadata": {"strategy": "graphrag", "pipeline_version": 2},
                "stats": {"entities": len(nodes), "relationships": len(edges),
                          "documents": len(self.tables["documents"]), "chunks": len(self.tables["text_units"])}}


class IndexRepository:
    def __init__(self, root, output=None):
        self.root = Path(root).resolve()
        self.output_override = Path(output).resolve() if output else None
        self._snapshot = None
        self._lock = Lock()

    def output(self):
        if self.output_override:
            return self.output_override
        config_file = next((self.root / name for name in ("settings.yaml", "settings.yml", "settings.json") if (self.root / name).is_file()), None)
        try:
            config = yaml.safe_load(config_file.read_text(encoding="utf-8")) if config_file else {}
        except (yaml.YAMLError, OSError):
            raise IndexUnavailable("无法读取 settings 配置，请修正 YAML/JSON 后刷新。") from None
        if config is not None and not isinstance(config, dict):
            raise IndexUnavailable("settings 配置必须是对象。")
        storage = (config or {}).get("output_storage", {})
        if storage.get("type", "file") != "file":
            raise IndexUnavailable("工作台当前读取本地 file 输出；请将官方索引导出为本地 Parquet。")
        environment = {**dotenv_values(self.root / ".env"), **os.environ}
        try:
            configured = Path(Template(storage.get("base_dir", "output")).substitute(environment))
        except (KeyError, ValueError, TypeError):
            raise IndexUnavailable("settings 中的输出目录变量尚未配置，请检查资料目录 .env。") from None
        return configured.resolve() if configured.is_absolute() else (self.root / configured).resolve()

    def fingerprint(self, output):
        try:
            values = [(name, (output / f"{name}.parquet").stat().st_mtime_ns,
                       (output / f"{name}.parquet").stat().st_size) for name in TABLES]
            covariates = output / "covariates.parquet"
            values.append(("covariates", covariates.stat().st_mtime_ns, covariates.stat().st_size)
                          if covariates.exists() else ("covariates", None, None))
            marker = output / "workbench-fixture.json"
            if marker.exists():
                values.append(("fixture", marker.stat().st_mtime_ns, marker.stat().st_size))
        except FileNotFoundError:
            raise IndexUnavailable("尚无完整官方索引。请先配置 settings.yaml，再执行 graphrag index --root <资料目录>。") from None
        return hashlib.sha256(json.dumps([str(output), values]).encode()).hexdigest()[:24]

    def load(self, revision=None):
        with self._lock:
            output = self.output()
            fingerprint = self.fingerprint(output)
            if self._snapshot is None or self._snapshot.revision != fingerprint:
                try:
                    tables = {name: pd.read_parquet(output / f"{name}.parquet") for name in TABLES}
                    if (output / "covariates.parquet").is_file():
                        tables["covariates"] = pd.read_parquet(output / "covariates.parquet")
                    self.validate(tables)
                except (KeyError, ValueError, OSError) as exc:
                    raise IndexUnavailable("官方索引表不完整或来源关联失配，请完成构建后刷新。") from exc
                if fingerprint != self.fingerprint(output):
                    raise IndexUnavailable("索引正在变化，请完成官方构建后刷新。")
                self._snapshot = Snapshot(fingerprint, tables, (output / "workbench-fixture.json").is_file())
            if revision and revision != fingerprint:
                raise IndexUnavailable("索引已变化，请刷新页面后重新查询。")
            return self._snapshot

    @staticmethod
    def validate(tables):
        identities = {}
        for name in TABLES:
            table = tables[name]
            if "id" not in table or table["id"].isna().any() or table["id"].duplicated().any():
                raise ValueError("Invalid IDs: " + name)
            identities[name] = set(table["id"])
        entities = tables["entities"]
        if entities["title"].duplicated().any():
            raise ValueError("Ambiguous relationship titles")
        titles = set(entities["title"])
        for row in records(tables["relationships"]):
            if row["source"] not in titles or row["target"] not in titles:
                raise ValueError("Unknown relationship endpoint")
        for row in records(tables["text_units"]):
            if row["document_id"] not in identities["documents"]:
                raise ValueError("Unknown document")
        for name in ("entities", "relationships", "communities"):
            for row in records(tables[name]):
                if not set(row.get("text_unit_ids") or []) <= identities["text_units"]:
                    raise ValueError("Unknown text unit")
        for row in records(tables["communities"]):
            if not set(row["entity_ids"]) <= identities["entities"] or not set(row["relationship_ids"]) <= identities["relationships"]:
                raise ValueError("Unknown community member")
