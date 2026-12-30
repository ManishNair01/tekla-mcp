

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

Another 61 tools cover the wider modelling workflow:

| Group | Tools |
|---|---|
| Select and view | `select_elements_by_filter`, `select_elements_by_filter_name`, `select_elements_by_guid`, `select_elements_assemblies_or_main_parts`, `zoom_to_selection`, `show_only_selected`, `draw_elements_labels`, `manage_visualization` |
| Properties & catalogs | `get_elements_properties`, `get_all_elements_udas`, `set_elements_udas`, `query_catalogs_and_settings` |
| Create & detail | `read_drawing_geometry`, `import_drawing_to_grid`, `create_steel_members`, `create_curved_beams`, `create_plates`, `create_advanced_parts`, `create_bolts`, `create_welds`, `detail_parts`, `manage_assemblies`, `create_connection`, `put_components`, `remove_components` |
| Concrete & rebar | `create_reinforcement`, `list_reinforcement`, `manage_pours` |
| Edit | `modify_elements`, `move_elements`, `copy_elements`, `mirror_elements`, `delete_elements`, `cut_elements_with_zero_class_parts`, `convert_cut_parts_to_real_parts` |
| Workspace & check | `run_clash_check`, `manage_model_workspace` |
| Number and draw | `run_numbering`, `list_drawings`, `create_drawings`, `manage_drawings`, `annotate_drawing`, `sketch_in_drawing`, `place_cad_file`, `remove_cad_file`, `add_report_to_drawing`, `print_drawings` |
| Export and report | `export_to_csv`, `export_to_xlsx`, `export_to_step`, `export_to_ifc`, `export_fabrication_and_model`, `export_pdf_to_cad`, `generate_reports` |
| Planning, collaboration & analysis | `manage_phases`, `manage_tasks`, `manage_reference_models`, `manage_point_clouds`, `manage_model_sharing`, `manage_loads`, `manage_analysis_models` |

Many of these change the model, so try them on a practice model first.

### Curved beams and pipe bends

`create_curved_beams` makes each curve one part, instead of a row of short straight pieces. Describe it in one of two ways:

- `start`, `through` and `end`: one arc, where `through` is any point on it between the ends.
- `points` and `radius`: straight legs with a bend at every corner, so a pipe run and its bends can be one part. `radius` can be a list with one number for each corner.

The radius is to the line through the points: the centre line, unless you set `depth` or `plane`. Tekla accepts a bend that is too tight for its profile and leaves a part with no body, so the tool checks each part after making it. If one fails, none of the list is kept. Tekla also cannot build two bends that touch, so 0.1 mm stays straight between them. In reports, Tekla gives the length along the inside of the curve, which is shorter than the centre line.

### Placing a DXF or DWG

`place_cad_file` puts a file behind your work, with the file's 0,0 on a model point you give:

- `target: "model"` inserts it as a reference model.
- `target: "drawing"` draws it in a view of a drawing, at the view's scale. Tekla does not say where a file sits inside its frame, so the tool adds a dot beyond two corners of a copy of the DXF and checks the size Tekla reports. If the size is not what it expects, it places nothing. The copies are kept in the model folder's `CAD in drawings` folder, because the drawing reads them. A DWG is placed only if it measures right without the dots; DXF is the safer choice.

`remove_cad_file` takes a file out again, from the model or from a drawing. It lists what it found and waits for `confirm`. The file on your disk stays.

`create_drawings` takes a `sheet_size` from A0 to A4 for general arrangements.

### Printing drawings

`print_drawings` writes PDFs true to scale, with the sheet in the middle of the smallest A size that holds it. A drawing too big for the paper asked for is shrunk, and the reply says so. Print the PDFs at 100% (actual size), not fit to page.

### PDF to DXF or DWG

`export_pdf_to_cad` turns a PDF drawing into a `.dxf` or `.dwg` in AutoCAD 2013 format. It works with Tekla closed.

- Lines, circles, arcs, fills, dashes, line widths, colours and texts are kept. Layers are the PDF's own if it has them, otherwise one per colour and line width.
- Pictures, logos and scans are not converted. A PDF that is only a scan is refused.
- Where lettering is drawn as lines, it stays lines. The words behind it go on the layer `PDF_TEXT_HIDDEN`, which is switched off.
- A sheet whose lettering runs sideways is turned upright (`rotate` overrides this). Some PDF printers cut every line into tiny dashes; those are joined up again.
- Sizes are millimetres on paper unless you give a scale, such as 50 for 1:50. Sheets are often printed a few percent off scale to fit the paper, so check one known dimension and adjust the scale.

## How it works

AI client → `server.py` (MCP Python SDK) → Tekla Open API (.NET, through pythonnet)

`server.py` holds the first five tools and `tools.py` the rest. `remote.py` is the HTTP mode and `oauth.py` its sign-in. `connection.py` reconnects after Tekla is restarted. `manifest.json` describes the Claude Desktop extension. `tekla_model.py` and `operations.py` do their Tekla work, with `drawings.py`, `printing.py`, `exporters.py` and `reports.py` for documents. `cad_reader.py` reads DWG and DXF files with [ACadSharp](https://github.com/DomCR/ACadSharp) (MIT licence, in `vendor/`), and `drawing_import.py` turns their plan views into grids and members. `cad_placing.py` places them in the model or a drawing. `curved_beams.py` makes curved beams and bends. `detailing.py` holds bolts, welds, cuts and assemblies, `concrete.py` reinforcement and pours, `analysis.py` loads and analysis models, `drawing_ops.py` edits to drawings, `fabrication_exports.py` NC, MIS and DGN files, `workspace.py` views, clashes, catalogs and the work plane, `project_planning.py` phases and tasks, and `collaboration.py` reference models, point clouds and model sharing. They share `model_objects.py`, which checks what Tekla made and takes out what failed. `pdf_to_cad.py` converts PDF drawings to DXF or DWG, reading them with [pypdfium2](https://github.com/pypdfium2-team/pypdfium2) (BSD-3-Clause and Apache-2.0).

## Setup

Needs Windows, Tekla Structures 2026, [uv](https://docs.astral.sh/uv/) and Python 3.11 or newer. Open a model in Tekla, then from this folder:

```
uv sync
claude mcp add tekla-mcp --scope user '--' uv run --directory <full path to this folder> server.py
```

If Tekla is installed elsewhere, change `TEKLA_BIN` in `server.py`.

## Apps on the same PC

**Let your AI agent do it.** Give it [INSTALL_FOR_AGENTS.md](INSTALL_FOR_AGENTS.md) and the extension file, and ask it to follow the steps.

These start `server.py` themselves, so they need no key, tunnel or web server. Claude Code is covered under [Setup](#setup).

**Claude Desktop, as an extension.** No config file to edit. [Download `tekla-mcp-0.1.10.mcpb`](https://github.com/ManishNair01/tekla-mcp/releases/download/v0.1.10/tekla-mcp-0.1.10.mcpb) (an early release, see [its notes](https://github.com/ManishNair01/tekla-mcp/releases/tag/v0.1.10)), then double-click it, or in Claude Desktop open **Settings** → **Extensions** → **Advanced settings** → **Install Extension…** and pick the file. Newer versions reach Extensions through **Settings** → **Desktop app** → **Manage**. The only setting is the Tekla `bin` folder, which is filled in for a standard install. Claude Desktop sets up Python and the packages itself.

To build the file from this folder (needs [Node.js](https://nodejs.org/)):

```
npx @anthropic-ai/mcpb pack . dist/tekla-mcp.mcpb
```

**Claude Desktop, by hand.** Instead of the extension, open **Settings** → **Developer** → **Edit Config**, add this, then quit and reopen the app:

```json
{"mcpServers": {"tekla": {"command": "uv", "args": ["run", "--directory", "C:\\path\\to\\tekla-mcp", "server.py"]}}}
```

**OpenAI Codex.** Add this to `~/.codex/config.toml`:

```toml
[mcp_servers.tekla]
command = "uv"
args = ["run", "--directory", 'C:\path\to\tekla-mcp', "server.py"]
```

**Google Antigravity** (app, IDE or CLI):

```
agy mcp add tekla '--' uv run --directory C:\path\to\tekla-mcp server.py
```

Only the Claude Code setup has been tried inside its app. Extension 0.1.9 has been installed in Claude Desktop; 0.1.10 has been run unpacked. The others follow each vendor's documentation.

## Remote use

Web apps such as claude.ai, ChatGPT and the Gemini app cannot start a program on your PC. For those, the server runs over HTTP (Streamable HTTP), protected by an access key.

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

The address to give your AI app is `https://<host name>/mcp`.

The server itself listens on your PC only; the tunnel or proxy supplies HTTPS. Tekla still has to be running with a model open, and exports and drawings are saved on that PC. Over HTTP, `create_steel_members` does not take `members_file`, and the drawing tools cannot be given a file path.

### Signing in

An app can get in two ways:

- **Sign in (OAuth).** The app opens a page on your server, you type the key there, and the app receives its own tokens. It never sees the key. Tokens renew for up to 30 days at a time; changing the key ends all of them.
- **Send the key.** An app that lets you set a request header can send `X-API-Key`, or `Authorization: Bearer <key>`.

Sign-ins are only returned to claude.ai, claude.com, chatgpt.com, antigravity.google and your own PC. If another app is refused, the server window names its site; add it with `--allow-redirect <site>` only if you recognise it.

A quick tunnel gets a new address each time it starts, so you would have to add the connector again. Use a tunnel with a fixed address for regular use.

### Claude (web, desktop and mobile)

Add a custom connector with the address above and sign in when asked. Custom connectors are [available on every plan](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp); Free allows one.

### ChatGPT

In ChatGPT on the web, add a custom MCP server with the address above and choose **OAuth**. OpenAI's [help article](https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt) offers this to Business, Enterprise and Edu workspaces, so your plan may not have it.

### Gemini app

At gemini.google.com, open **Settings** → **Connected Apps**, add a custom app and enter the address. [Google requires](https://support.google.com/gemini/answer/17209137) you to be 18 or over, in the US, on a personal account, with History on. Google does not publish the site it returns to after sign-in, so expect to need `--allow-redirect`.

Elsewhere, use Antigravity on the same PC.

The claude.ai connector has been tried, with read-only calls; ChatGPT and the Gemini app have not. Plans and menus are as of December 2026.

### Microsoft Copilot Studio

In your agent, open **Tools**, then **Add a tool** → **New tool** → **Model Context Protocol**. Enter the address above, choose **API key** authentication of type **Header**, with the header name `X-API-Key`, then create a connection with your key. These steps follow [Microsoft's guide](https://learn.microsoft.com/en-us/microsoft-copilot-studio/mcp-add-existing-server-to-agent); they have not been tried with this server.

## Tests

`uv run pytest` runs the tests, using fakes in Tekla's place.

## Credits

The idea, and the names of a number of these tools, come from [YuriyKirillov/TeklaMCPServer](https://github.com/YuriyKirillov/TeklaMCPServer). Several tools were first built in [my fork](https://github.com/ManishNair01/TeklaMCPServer) of it. No code from the original is included here.

## Licence

Copyright (C) 2026 Manish Nair. Released under the [GNU General Public License v3](LICENSE).
