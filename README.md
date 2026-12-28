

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

## How it works

AI client → `server.py` (MCP Python SDK) → Tekla Open API (.NET, through pythonnet)

`server.py` holds the first five tools and `tools.py` the other 31. `remote.py` is the HTTP mode. `tekla_model.py` and `operations.py` do their Tekla work, with `drawings.py`, `exporters.py` and `reports.py` for documents.

## Setup

Needs Windows, Tekla Structures 2026, [uv](https://docs.astral.sh/uv/) and Python 3.11 or newer. Open a model in Tekla, then from this folder:

```
uv sync
claude mcp add tekla-mcp --scope user -- uv run --directory <full path to this folder> server.py
```

If Tekla is installed elsewhere, change `TEKLA_BIN` in `server.py`.

## Remote use

Some AI apps, such as Microsoft Copilot Studio, cannot start a program on your PC. For those, the server can run over HTTP (Streamable HTTP) with an access key.

**Anyone who has the key can change and delete parts in your open model.** Keep it private, and stop the server when you are done.

1. Make a key, once:

   ```
   uv run python -c "import secrets; print(secrets.token_urlsafe(32))"
   ```

2. Start an HTTPS tunnel or reverse proxy that forwards to port 8000, and note its host name. For a quick test with Cloudflare Tunnel: `cloudflared tunnel --url http://localhost:8000`

3. In PowerShell, start the server with your key and that host name:

   ```
   $env:TEKLA_MCP_KEY = "<your key>"
   uv run server.py --http --public-host <host name>
   ```

The address to give your AI app is `https://<host name>/mcp`. It sends the key as an `X-API-Key` header, or as `Authorization: Bearer <key>`.

The server itself listens on your PC only; the tunnel or proxy supplies HTTPS. Tekla still has to be running with a model open, and exports and drawings are saved on that PC. Over HTTP, `create_steel_members` does not take `members_file`.

This is one shared key, not a sign-in for each person. Apps that only offer OAuth sign-in for custom servers cannot use it.

### Microsoft Copilot Studio

In your agent, open **Tools**, then **Add a tool** → **New tool** → **Model Context Protocol**. Enter the address above, choose **API key** authentication of type **Header**, with the header name `X-API-Key`, then create a connection with your key. These steps follow [Microsoft's guide](https://learn.microsoft.com/en-us/microsoft-copilot-studio/mcp-add-existing-server-to-agent); they have not been tried with this server.

## Tests

`uv run pytest` runs the tests, using fakes in Tekla's place.

## Credits

The idea, and the names of a number of these tools, come from [YuriyKirillov/TeklaMCPServer](https://github.com/YuriyKirillov/TeklaMCPServer). Several tools were first built in [my fork](https://github.com/ManishNair01/TeklaMCPServer) of it. No code from the original is included here.

## Licence

Copyright (C) 2026 Manish Nair. Released under the [GNU General Public License v3](LICENSE).
