

https://github.com/user-attachments/assets/718d7041-eb92-4885-81da-42b7518c0cf5

# Tekla MCP Server

Enables the utilization of an AI agent to read and edit a Tekla Structures model with a plain language prompt, thriugh the Model Context Protocol (MCP)

## Tools

| Tool | What it does |
|---|---|
| `ping` | Checks that the server is running |
| `get_model_info` | Name and folder of the open model |
| `list_parts` | Finds parts by name or profile |
| `create_beam` | Previews a beam, then creates it once confirmed |
| `export_csv` | Saves a parts list with weights |

## How it works

AI client → `server.py` (MCP Python SDK) → Tekla Open API (.NET, through pythonnet)

## Setup

Needs Windows, Tekla Structures 2026, [uv](https://docs.astral.sh/uv/) and Python 3.11 or newer. Open a model in Tekla, then from this folder:

```
uv sync
claude mcp add tekla-mcp --scope user -- uv run --directory <full path to this folder> server.py
```

If Tekla is installed elsewhere, change `TEKLA_BIN` in `server.py`.

## Tests

`uv run pytest` runs without Tekla, using a fake in its place.
