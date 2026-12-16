"""Visualisation cells, adapted from the BioBB tutorials (Mol* via molviewspec, plotly)."""

from __future__ import annotations


def structure_viewer(var: str, fmt: str) -> str:
    return f'''# Show structure with Mol*
from pathlib import Path
import molviewspec as mvs

builder = mvs.create_builder()
structure = builder.download(url={var}).parse(format={fmt!r}).model_structure()
structure.component(selector='polymer').representation(type='cartoon').color(custom={{'molstar_color_theme_name': 'secondary-structure'}})
structure.component(selector='ligand').representation(type='ball_and_stick').color(custom={{
    'molstar_color_theme_name': 'element-symbol',
    'molstar_color_theme_params': {{'carbonColor': {{'name': 'element-symbol', 'params': {{}}}}}}
}})
structure.component(selector='ion').representation(type='spacefill')
builder.molstar_notebook(data={{{var}: Path({var}).read_bytes()}}, width='100%', height=600)'''


def xvg_plot(var: str, title: str, per_item: bool = False) -> str:
    read = '''import plotly.graph_objs as go

def read_xvg(path):
    """Columns and labels of a GROMACS/BioBB xvg file."""
    x, ys, labels, xlabel, ylabel = [], [], [], '', ''
    for line in open(path):
        if line.startswith('@'):
            words = line.split('"')
            if 'xaxis' in line and 'label' in line and len(words) > 1:
                xlabel = words[1]
            elif 'yaxis' in line and 'label' in line and len(words) > 1:
                ylabel = words[1]
            elif 'legend' in line and len(words) > 1 and line.split()[1].startswith('s'):
                labels.append(words[1])
            continue
        if line.startswith('#') or not line.strip():
            continue
        values = [float(v) for v in line.split()]
        x.append(values[0])
        ys.append(values[1:])
    columns = list(zip(*ys)) if ys else []
    labels += [f'column {i + 1}' for i in range(len(labels), len(columns))]
    return x, columns, labels, xlabel, ylabel
'''
    if per_item:
        body = f'''
fig = go.Figure()
for item, path in {var}.items():
    x, columns, labels, xlabel, ylabel = read_xvg(path)
    for column, label in zip(columns, labels):
        fig.add_trace(go.Scatter(x=x, y=column, mode='lines', name=f'{{item}} {{label}}'))
fig.update_layout(title={title!r}, xaxis_title=xlabel, yaxis_title=ylabel, height=500)
fig.show()'''
    else:
        body = f'''
x, columns, labels, xlabel, ylabel = read_xvg({var})
fig = go.Figure([go.Scatter(x=x, y=column, mode='lines', name=label) for column, label in zip(columns, labels)])
fig.update_layout(title={title!r}, xaxis_title=xlabel, yaxis_title=ylabel, height=500)
fig.show()'''
    return "# Plot " + var + "\n" + read + body
