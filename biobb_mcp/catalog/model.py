"""Data model of the BioBB catalog: packages, blocks and curated workflows."""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, Field

from biobb_mcp.spec import WorkflowSpec


class FileFormat(BaseModel):
    ext: str
    pattern: str
    edam: str | None = None
    description: str | None = None


class Port(BaseModel):
    """An input or output file argument of a block."""

    name: str
    io: Literal["input", "output"]
    required: bool = False
    description: str = ""
    formats: list[FileFormat] = Field(default_factory=list)
    sample: str | None = None

    @property
    def exts(self) -> list[str]:
        return [f.ext for f in self.formats]

    def accepts(self, filename: str) -> bool:
        """True if the file name matches one of the port's extension patterns (or the port has none)."""
        if not self.formats:
            return True
        if any(f.ext.lower() in ("directory", "dir", "folder") for f in self.formats) and "." not in filename.split("/")[-1]:
            return True
        for f in self.formats:
            try:
                if re.match(f.pattern, filename, flags=re.IGNORECASE):
                    return True
            except re.error:
                if filename.lower().endswith("." + f.ext.lower()):
                    return True
        return False


class Property(BaseModel):
    name: str
    type: str = "string"
    default: Any = None
    description: str = ""
    enum: list[Any] | None = None
    min: float | None = None
    max: float | None = None
    common: bool = False


class BlockExample(BaseModel):
    source: Literal["docstring", "test_config", "workflow"]
    text: str = ""
    properties: dict[str, Any] | None = None
    workflow: str | None = None


class Block(BaseModel):
    name: str
    class_name: str = ""
    package: str
    module: str
    title: str = ""
    summary: str = ""
    description: str = ""
    wrapped_software: dict[str, Any] = Field(default_factory=dict)
    docs_url: str | None = None
    schema_id: str | None = None
    ports: list[Port] = Field(default_factory=list)
    properties: list[Property] = Field(default_factory=list)
    examples: list[BlockExample] = Field(default_factory=list)

    @property
    def import_line(self) -> str:
        return f"from {self.module} import {self.name}"

    def port(self, name: str) -> Port | None:
        return next((p for p in self.ports if p.name == name), None)

    def prop(self, name: str) -> Property | None:
        return next((p for p in self.properties if p.name == name), None)

    @property
    def inputs(self) -> list[Port]:
        return [p for p in self.ports if p.io == "input"]

    @property
    def outputs(self) -> list[Port]:
        return [p for p in self.ports if p.io == "output"]


class Package(BaseModel):
    name: str
    description: str = ""
    version: str
    tag: str | None = None
    github: str | None = None
    docs_url: str | None = None
    conda: str | None = None
    keywords: list[str] = Field(default_factory=list)
    blocks: list[str] = Field(default_factory=list)


class BlockUsage(BaseModel):
    """How a block is used in the curated workflows (the co-usage index)."""

    after: dict[str, int] = Field(default_factory=dict)
    before: dict[str, int] = Field(default_factory=dict)
    workflows: list[str] = Field(default_factory=list)
    property_examples: list[BlockExample] = Field(default_factory=list)


class WorkflowRecipe(BaseModel):
    name: str
    title: str
    summary: str = ""
    readme: str = ""
    repo_url: str | None = None
    notebook_url: str | None = None
    kind: Literal["linear", "logic"] = "linear"
    packages: list[str] = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    conda_extras: list[str] = Field(default_factory=list)
    templates: dict[str, WorkflowSpec] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)


class Catalog(BaseModel):
    catalog_version: Literal["1"] = "1"
    built_at: str
    builder_version: str = ""
    release_set: str | None = None
    sources: dict[str, str] = Field(default_factory=dict)
    packages: dict[str, Package] = Field(default_factory=dict)
    blocks: dict[str, Block] = Field(default_factory=dict)
    workflows: dict[str, WorkflowRecipe] = Field(default_factory=dict)
    usage: dict[str, BlockUsage] = Field(default_factory=dict)
    skipped: dict[str, str] = Field(default_factory=dict)

    def block(self, name: str) -> Block | None:
        return self.blocks.get(name)
