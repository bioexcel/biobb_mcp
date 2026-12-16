"""WorkflowSpec: the intermediate representation every project is built from.

A spec is an ordered list of steps:

* ``block`` steps run one BioBB building block. ``paths`` maps each file argument (port) of the
  block to ``file:<name>`` (a file the user provides, declared in ``inputs``),
  ``dependency/<step>/<port>`` (an output of an earlier step, as in biobb_workflows' workflow.yml),
  ``var:<variable>`` (a path held in a variable set by an earlier code step or a parameter), or, for
  outputs, the output file name. File names and string properties may hold ``{placeholders}``:
  parameters, the loop variable of a ``foreach`` group, or variables defined by earlier code steps.
* ``code`` steps hold short Python for glue that no block covers.
* ``foreach`` groups repeat their steps for every item of a list parameter, one folder per item.

Template references: in a spec derived from a curated workflow (``based_on``), ``doc`` and ``code``
fields may be the string ``"@template"``, meaning "the text of the step with the same name in the
template".
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Iterator, Literal, Union

from pydantic import BaseModel, ConfigDict, Field

TEMPLATE_REF = "@template"
IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
FLAVOURS = ("jupyter", "python")


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class InputFile(_Model):
    name: str = Field(description="File name (relative path) the user provides, e.g. 'structure.pdb'. May hold {parameter} placeholders.")
    var: str | None = Field(default=None, description="Notebook variable holding the path (default derived from the name).")
    description: str = ""
    sample_url: str | None = Field(default=None, description="Where to download an example of this file.")


class BlockStep(_Model):
    kind: Literal["block"] = "block"
    name: str = Field(description="Unique step name (identifier), e.g. 'step4_pdb2gmx'.")
    tool: str = Field(description="Building block name, e.g. 'pdb2gmx'.")
    title: str | None = Field(default=None, description="Short human title of the step.")
    doc: str | None = Field(default=None, description="Markdown shown before the step in the notebook, or '@template'.")
    paths: dict[str, str] = Field(default_factory=dict)
    properties: dict[str, Any] = Field(default_factory=dict)
    vars: dict[str, str] = Field(default_factory=dict, description="Optional variable names for output ports.")
    when: str | None = Field(default=None, description="Name of a boolean parameter: the step runs only if it is true.")
    viz: Literal["auto", "none"] = "auto"


class CodeStep(_Model):
    kind: Literal["code"] = "code"
    name: str
    title: str | None = None
    doc: str | None = None
    code: str = Field(description="Python code, or '@template'. No shell escapes (! or %).")
    flavours: list[Literal["jupyter", "python"]] = Field(default_factory=lambda: ["jupyter", "python"])
    scope: Literal["main", "module"] = "main"
    origin: Literal["custom", "curated"] = "custom"
    when: str | None = None


InnerStep = Annotated[Union[BlockStep, CodeStep], Field(discriminator="kind")]


class ForeachGroup(_Model):
    kind: Literal["foreach"] = "foreach"
    name: str
    over: str = Field(description="Name of a list parameter to iterate over.")
    var: str = Field(default="item", description="Loop variable, usable as {item} in file names and properties.")
    title: str | None = None
    doc: str | None = None
    steps: list[InnerStep] = Field(default_factory=list)


Step = Annotated[Union[BlockStep, CodeStep, ForeachGroup], Field(discriminator="kind")]


class WorkflowSpec(_Model):
    spec_version: Literal["1"] = "1"
    name: str = Field(description="Project slug used for file names, e.g. 'lysozyme_md_setup'.")
    title: str
    description: str = ""
    based_on: str | None = Field(default=None, description="'<workflow>/<flavour>' of the curated template this spec derives from.")
    parameters: dict[str, Any] = Field(default_factory=dict)
    parameters_doc: str = Field(default="", description="Markdown describing the parameters (notebook 'Input parameters' section), or '@template'.")
    inputs: list[InputFile] = Field(default_factory=list)
    global_properties: dict[str, Any] = Field(default_factory=dict)
    extra_config: dict[str, Any] = Field(default_factory=dict, description="Extra workflow.yml step entries read only by python code steps.")
    steps: list[Step] = Field(default_factory=list)

    # -- traversal helpers -------------------------------------------------------------------
    def iter_steps(self) -> Iterator[tuple[BlockStep | CodeStep, ForeachGroup | None]]:
        """All block and code steps in execution order, with their foreach group (or None)."""
        for s in self.steps:
            if isinstance(s, ForeachGroup):
                for inner in s.steps:
                    yield inner, s
            else:
                yield s, None

    def block_steps(self) -> list[BlockStep]:
        return [s for s, _ in self.iter_steps() if isinstance(s, BlockStep)]

    def step_map(self) -> dict[str, tuple[BlockStep | CodeStep, ForeachGroup | None, int]]:
        return {s.name: (s, g, i) for i, (s, g) in enumerate(self.iter_steps())}

    def tools(self) -> list[str]:
        return [s.tool for s in self.block_steps()]


# -- small helpers shared by validator and renderers --------------------------------------------

def placeholders(value: Any) -> set[str]:
    """Placeholder names used anywhere inside a (possibly nested) value."""
    found: set[str] = set()
    if isinstance(value, str):
        found.update(PLACEHOLDER_RE.findall(value))
    elif isinstance(value, dict):
        for v in value.values():
            found |= placeholders(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            found |= placeholders(v)
    return found


def substitute(value: Any, mapping: dict[str, Any]) -> Any:
    """Replace placeholders whose names are in mapping; a string that is exactly '{x}' takes x's value (any type)."""
    if isinstance(value, str):
        m = re.fullmatch(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", value)
        if m and m.group(1) in mapping:
            return mapping[m.group(1)]
        return PLACEHOLDER_RE.sub(lambda mm: str(mapping[mm.group(1)]) if mm.group(1) in mapping else mm.group(0), value)
    if isinstance(value, dict):
        return {k: substitute(v, mapping) for k, v in value.items()}
    if isinstance(value, list):
        return [substitute(v, mapping) for v in value]
    return value


def short_port(port: str) -> str:
    s = port
    for prefix in ("output_", "input_"):
        if s.startswith(prefix):
            s = s[len(prefix):]
    if s.endswith("_path"):
        s = s[: -len("_path")]
    return s or port


def output_var(step: BlockStep, port: str) -> str:
    """Variable that holds the path of a block step's output (both flavours)."""
    if port in step.vars:
        return step.vars[port]
    name = f"{step.name}_{short_port(port)}"
    name = re.sub(r"\W", "_", name)
    if not IDENT_RE.match(name):
        name = "v_" + name
    return name


def input_var(inp: InputFile) -> str:
    if inp.var:
        return inp.var
    m = re.fullmatch(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", inp.name)
    if m:
        return m.group(1) + "_file"
    base = PLACEHOLDER_RE.sub(lambda m: m.group(1), inp.name.split("/")[-1])
    name = re.sub(r"\W", "_", base)
    if not IDENT_RE.match(name):
        name = "input_" + name
    return name


def parse_ref(value: str) -> tuple[str, str, str | None]:
    """Classify a path value: ('file', name, None), ('dependency', step, port), ('var', name, None) or ('output', name, None)."""
    if value.startswith("file:"):
        return "file", value[len("file:"):], None
    if value.startswith("dependency/"):
        parts = value.split("/")
        if len(parts) == 3:
            return "dependency", parts[1], parts[2]
        return "dependency", "/".join(parts[1:-1]), parts[-1]
    if value.startswith("var:"):
        return "var", value[len("var:"):], None
    return "output", value, None
