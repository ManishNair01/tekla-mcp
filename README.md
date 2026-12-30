

https://github.com/user-attachments/assets/718d7041-eb92-4885-81da-42b7518c0cf5

*The demo video above shows the basic functionality. The [Tools](#tools) section lists everything the server can do.*

# Tekla MCP Server

Enables the utilization of an AI agent to read and edit a Tekla Structures model with a plain language prompt, through the Model Context Protocol (MCP)

## Tools

| Tool | What it does |
|---|---|
| `ping` | Checks that the server is running |
| `get_model_info` | Name and folder of the open model |
| `list_parts` | Finds parts by name or profile |
| `create_beam` | Previews a beam, then creates it once confirmed |
| `export_csv` | Saves a parts list with weights |

Another 31 tools cover the wider modelling workflow:

| Group | Tools |
|---|---|
| Select and view | `select_elements_by_filter`, `select_elements_by_filter_name`, `select_elements_by_guid`, `select_elements_assemblies_or_main_parts`, `zoom_to_selection`, `show_only_selected`, `draw_elements_labels` |
| Properties | `get_elements_properties`, `get_all_elements_udas`, `set_elements_udas` |
| Create | `create_steel_members`, `create_plates`, `create_connection`, `put_components`, `remove_components` |
| Edit | `modify_elements`, `move_elements`, `copy_elements`, `mirror_elements`, `delete_elements`, `cut_elements_with_zero_class_parts`, `convert_cut_parts_to_real_parts` |
| Number and draw | `run_numbering`, `list_drawings`, `create_drawings`, `print_drawings` |
| Export and report | `export_to_csv`, `export_to_xlsx`, `export_to_step`, `export_to_ifc`, `generate_reports` |

Many of these change the model, so try them on a practice model first.

### Printing drawings

`print_drawings` writes PDFs true to scale, with the sheet in the middle of the smallest A size that holds it. A drawing too big for the paper asked for is shrunk, and the reply says so. Print the PDFs at 100% (actual size), not fit to page.

## How it works

AI client → `server.py` (MCP Python SDK) → Tekla Open API (.NET, through pythonnet)

`server.py` holds the first five tools and `tools.py` the other 31. `tekla_model.py` and `operations.py` do their Tekla work, with `drawings.py`, `exporters.py` and `reports.py` for documents.

## Setup

Needs Windows, Tekla Structures 2026, [uv](https://docs.astral.sh/uv/) and Python 3.11 or newer. Open a model in Tekla, then from this folder:

```
uv sync
claude mcp add tekla-mcp --scope user -- uv run --directory <full path to this folder> server.py
```

If Tekla is installed elsewhere, change `TEKLA_BIN` in `server.py`.

## Tests

`uv run pytest` runs the tests, using fakes in Tekla's place.

## Credits

The idea, and the names of a number of these tools, come from [YuriyKirillov/TeklaMCPServer](https://github.com/YuriyKirillov/TeklaMCPServer). Several tools were first built in [my fork](https://github.com/ManishNair01/TeklaMCPServer) of it. No code from the original is included here.

## Licence

Copyright (C) 2026 Manish Nair. Released under the [GNU General Public License v3](LICENSE).
