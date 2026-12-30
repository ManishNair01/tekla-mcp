"""The wider set of tools: selection, editing, drawings, exports and reports.

server.py gets them by using ServerWithTools in place of MCPServer.
"""
import json
import os
from typing import Any, Dict, List, Optional

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent, Tool

import analysis
import cad_placing
import curved_beams
import collaboration
import concrete
import detailing
import drawing_import
import drawing_ops
import drawings
import exporters
import fabrication_exports
import pdf_to_cad
import printing
import project_planning
import reports
import workspace
from remote import check_remote_arguments
from tekla_model import TeklaModel

NOTHING_SELECTED = "No elements selected. Please select elements first."

# Set when the first of these tools is called
tekla: Optional[TeklaModel] = None


def tool(name: str, description: str, properties=None, required=()) -> Tool:
    schema = {"type": "object", "properties": properties or {}}
    if required:
        schema["required"] = list(required)
    return Tool(name=name, description=description, inputSchema=schema)

# Arguments shared by the export tools
EXPORT_ARGUMENTS = {
    "file_path": {
        "type": "string",
        "description": "File name to use. Files are always saved in the model folder's "
                       "Exports folder; leave out for a timestamped name."
    },
    "whole_model": {
        "type": "boolean",
        "description": "Export every part in the model instead of the selected parts",
        "default": False
    },
    "overwrite": {
        "type": "boolean",
        "description": "Replace the file if it already exists",
        "default": False
    }
}

# Tools that only use Tekla for the folder to save in
WITHOUT_TEKLA = {"export_pdf_to_cad"}

DRAWING_TYPE = {"type": "string", "enum": list(drawings.KINDS)}

NAMES = {"type": "string"}
TOOLS = [
    tool("put_components",
         "CHANGES THE MODEL. Adds a one-part component (for example base plate 1047) to "
         "the start or end of every selected beam or column. To join parts to each other, "
         "use create_connection instead.",
         {"component_number": {"type": "integer", "description": "Tekla component number"},
          "component_name": {"type": "string",
                             "description": "A name for it, useful for removing it later"},
          "at": {"type": "string", "enum": ["start", "end"], "default": "start",
                 "description": "Which end. A column's start is usually its base"},
          "attributes_file": {"type": "string",
                              "description": "A saved component setting, e.g. 'standard'"},
          "custom_attributes": {"type": "object", "additionalProperties": True,
                                "description": "Component attribute values to set"}},
         required=["component_number"]),
    tool("remove_components",
         "CHANGES THE MODEL. Deletes components from the selected parts, matched by name, "
         "number or both.",
         {"component_name": NAMES, "component_number": {"type": "integer"}}),
    tool("select_elements_by_filter",
         "Select every part that matches all the criteria given (ignoring case). "
         "At least one is needed.",
         {"element_type": {"type": "string",
                           "description": "beam, column, slab, connection or cutting_part"},
          "name": NAMES, "profile": NAMES, "material": NAMES, "finish": NAMES,
          "phase": {"type": "integer", "description": "Phase number"}}),
    tool("select_elements_by_filter_name",
         "Select the objects matched by a selection filter saved in Tekla. Warns if that is "
         "every part in the model, as it is with an empty or badly written filter.",
         {"filter_name": {"type": "string", "description": "The saved filter's name"}},
         required=["filter_name"]),
    tool("select_elements_by_guid", "Select objects by their GUIDs.",
         {"guids": {"type": "array", "items": {"type": "string"}}},
         required=["guids"]),
    tool("select_elements_assemblies_or_main_parts",
         "Turn the selection into whole assemblies, or into their main parts only.",
         {"selection_type": {"type": "string", "enum": ["assemblies", "main_parts"]}},
         required=["selection_type"]),
    tool("draw_elements_labels",
         "Show temporary labels on the selected parts in the active view. "
         "The model is not changed.",
         {"label_properties": {"type": "array", "items": {"type": "string"},
                               "description": "Such as name, profile, material, class, "
                                              "weight, position, guid or a custom "
                                              "attribute name"}},
         required=["label_properties"]),
    tool("zoom_to_selection", "Zoom the open model views to the selected parts."),
    tool("show_only_selected",
         "Show just the selected objects in the current view. Only the view changes.",
         {"unselected": {"type": "string", "enum": ["hidden", "transparent", "sticks"],
                         "default": "hidden",
                         "description": "How to draw everything else"}}),
    tool("cut_elements_with_zero_class_parts",
         "CHANGES THE MODEL. Cuts the selected parts with the class 0 parts that overlap "
         "them.",
         {"delete_cutting_parts": {"type": "boolean", "default": False}}),
    tool("convert_cut_parts_to_real_parts",
         "CHANGES THE MODEL. Creates a real part from each part cut on the selected parts.",
         {"remove_cuts": {"type": "boolean", "default": False}}),
    tool("set_elements_udas",
         "CHANGES THE MODEL. Writes user-defined attributes to every selected object.",
         {"attributes": {"type": "object", "additionalProperties": True,
                         "description": "Attribute names and the values to write. "
                                        "Names are case-sensitive"},
          "keep_existing": {"type": "boolean", "default": False,
                            "description": "Leave values that are already filled in"}},
         required=["attributes"]),
    tool("get_all_elements_udas",
         "List every user-defined attribute on the selected objects."),
    tool("get_elements_properties",
         "Read name, profile, material, class, position and weight of the selected "
         "objects, as JSON.",
         {"include_custom_properties": {"type": "boolean", "default": False,
                                        "description": "Add user-defined attributes"}}),
    Tool(
        name="read_drawing_geometry",
        description="Read a DWG or DXF drawing (changes nothing). Returns JSON: entity counts "
                   "per layer, the plan views found, and lines, polylines, circles, arcs, block "
                   "inserts, texts and dimensions in millimetres. Narrow the list with layers, "
                   "types and window; page through it with limit and offset. Call it "
                       "before import_drawing_to_grid: suggested_layer_map says which "
                       "layers hold members, flanges and marks.",
        inputSchema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Full path of the .dwg or .dxf file"},
                "layers": {"type": "array", "items": {"type": "string"}},
                "types": {"type": "array", "items": {"type": "string", "enum": [
                    "line", "polyline", "circle", "arc", "insert", "text", "dimension",
                    "point"]}},
                "window": {"type": "array", "items": {"type": "number"},
                           "description": "[x1, y1, x2, y2] in drawing millimetres"},
                "origin": {"type": "array", "items": {"type": "number"},
                           "description": "[x, y] in the drawing to report as 0, 0"},
                "units": {"type": "string", "enum": ["mm", "cm", "m", "inch", "foot"],
                          "description": "One drawing unit, if the file does not say"},
                "limit": {"type": "integer", "default": 200},
                "offset": {"type": "integer", "default": 0},
                "output_file": {"type": "string",
                                "description": "Also write every matching entity to this .json"}
            },
            "required": ["path"]
        }
    ),
    Tool(
        name="import_drawing_to_grid",
        description="Turn the plan views of a DWG or DXF into grid lines and a member list. "
                   "Plan views are found by titles such as 'PLAN AT: +8000 LEVEL' and placed by "
                   "their grid bubbles. Take layer_map from read_drawing_geometry's "
                       "suggested_layer_map. By default it only checks and reports: the model is not "
                   "changed, and the planned parts are written to the model's DrawingImport "
                   "folder. It reports marks with no profile rather than guessing one. Set "
                   "check_only false ONLY after the user has seen the preview and confirmed; "
                   "then nothing is created unless every member is right.",
        inputSchema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Full path of the .dwg or .dxf file"},
                "layer_map": {
                    "type": "object",
                    "description": "Layer name to role: 'members' (two web lines per member), "
                                   "'centerlines' (one line each), 'flanges', 'marks' (member "
                                   "mark texts), 'ignore'; or to {profile, material, class} for "
                                   "a layer whose every line is that member"
                },
                "marks": {"type": "object",
                          "description": "Mark to {profile, material, class, rotation}, e.g. "
                                         "{'BS1': {'profile': 'ISMB200', 'material': 'E250'}}"},
                "marks_file": {"type": "string",
                               "description": "The same as marks, from a JSON file, such as the "
                                              "marks.json a check writes"},
                "material": {"type": "string", "description": "For marks without their own"},
                "levels": {"type": "array", "items": {"type": "number"},
                           "description": "Only these levels, in mm"},
                "base_level": {"type": "number",
                               "description": "Where the lowest columns start, in mm"},
                "skip_views": {"type": "array", "items": {"type": "integer"},
                               "description": "Ids of views to leave out, as reported"},
                "views": {"type": "array", "items": {"type": "object"},
                          "description": "Instead of finding them by title: {level, window}"},
                "origin": {"type": "array", "items": {"type": "number"},
                           "description": "Model [x, y, z] of the first grid intersection"},
                "units": {"type": "string", "enum": ["mm", "cm", "m", "inch", "foot"]},
                "snap": {"type": "number", "default": 400,
                         "description": "How far a member end may run on to its support, mm"},
                "replace_grid": {"type": "boolean", "default": False,
                                 "description": "Delete the model's other grids"},
                "check_only": {"type": "boolean", "default": True,
                               "description": "false creates the grid and members"}
            },
            "required": ["path", "layer_map"]
        }
    ),
    Tool(
        name="create_steel_members",
        description="CHANGES THE MODEL. Create beams and columns, and optionally a grid, from "
                   "a list, such as one read from a drawing. The whole list is checked first "
                   "and nothing is created if any entry is wrong. Coordinates are model "
                   "millimetres. For a level given as top of steel, set depth to 'behind'. "
                   "These are straight: use create_curved_beams for bends and curves.",
        inputSchema={
            "type": "object",
            "properties": {
                "members": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "profile": {"type": "string"},
                            "material": {"type": "string"},
                            "start": {"type": "array", "items": {"type": "number"},
                                      "description": "[x, y, z]"},
                            "end": {"type": "array", "items": {"type": "number"},
                                    "description": "[x, y, z]"},
                            "name": {"type": "string"},
                            "class": {"type": "string"},
                            "depth": {"type": "string", "enum": ["middle", "front", "behind"]},
                            "plane": {"type": "string", "enum": ["middle", "left", "right"]},
                            "rotation": {"type": "number", "description": "Degrees"}
                        },
                        "required": ["profile", "start", "end"]
                    }
                },
                "members_file": {
                    "type": "string",
                    "description": "JSON file with 'members' and optionally 'grid' and "
                                   "'material', instead of passing them here"
                },
                "material": {"type": "string", "description": "For members without their own"},
                "grid": {
                    "type": "object",
                    "description": "x, y, z positions in mm, with x_labels, y_labels, z_labels"
                },
                "replace_grid": {"type": "boolean", "default": False,
                                 "description": "Delete the model's other grids"},
                "check_only": {"type": "boolean", "default": False,
                               "description": "Check the list without changing the model"},
                "remove_batch": {
                    "type": "string",
                    "description": "Instead of creating, delete the members of this batch"
                }
            }
        }
    ),
    tool("create_curved_beams",
         "CHANGES THE MODEL. Create curved beams, pipe bends and whole pipe runs with their "
         "bends, each as one part instead of short straight pieces. Give each one either "
         "start, through and end for a single arc, or points and radius for straight legs "
         "with a bend at every corner. The radius is to the line through the points, which "
         "is the centre line unless depth or plane is set. The whole list is checked first "
         "and nothing is created if any entry is wrong. Coordinates are model millimetres.",
         {"members": {
             "type": "array",
             "items": {
                 "type": "object",
                 "properties": {
                     "profile": {"type": "string",
                                 "description": "Such as PD457*9.5 for a pipe"},
                     "material": {"type": "string"},
                     "start": {"type": "array", "items": {"type": "number"},
                               "description": "One arc: [x, y, z]"},
                     "through": {"type": "array", "items": {"type": "number"},
                                 "description": "One arc: any point on it between the ends"},
                     "end": {"type": "array", "items": {"type": "number"},
                             "description": "One arc: [x, y, z]"},
                     "points": {"type": "array",
                                "items": {"type": "array", "items": {"type": "number"}},
                                "description": "Legs with bends: the first end, each corner "
                                               "where the straight lines meet, the last end"},
                     "radius": {"description": "Legs with bends: a number, or a list with one "
                                               "for each corner; 0 leaves a corner sharp",
                                "anyOf": [{"type": "number"},
                                          {"type": "array", "items": {"type": "number"}}]},
                     "name": {"type": "string"},
                     "class": {"type": "string"},
                     "depth": {"type": "string", "enum": ["middle", "front", "behind"]},
                     "plane": {"type": "string", "enum": ["middle", "left", "right"]},
                     "rotation": {"type": "number", "description": "Degrees"}},
                 "required": ["profile"]}},
          "members_file": {"type": "string",
                           "description": "JSON file with 'members' and optionally 'material', "
                                          "instead of passing them here"},
          "material": {"type": "string", "description": "For members without their own"},
          "check_only": {"type": "boolean", "default": False,
                         "description": "Check the list without changing the model"},
          "remove_batch": {"type": "string",
                           "description": "Instead of creating, delete the members of this "
                                          "batch"}}),
    Tool(
        name="create_plates",
        description="CHANGES THE MODEL. Create contour plates and concrete slabs from a list "
                   "of outlines. The whole list is checked first and nothing is created if "
                   "any entry is wrong. Coordinates are model millimetres. Depth 'behind' "
                   "puts a flat plate below its points (points at top of steel), 'front' "
                   "above them; on an upright plate 'front' is towards +X or +Y.",
        inputSchema={
            "type": "object",
            "properties": {
                "plates": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "points": {
                                "type": "array",
                                "items": {"type": "array", "items": {"type": "number"}},
                                "description": "Corners [x, y, z] in order round the edge"
                            },
                            "thickness": {"type": "number", "description": "mm"},
                            "profile": {"type": "string",
                                        "description": "Instead of thickness, e.g. PL10"},
                            "material": {"type": "string"},
                            "name": {"type": "string"},
                            "class": {"type": "string"},
                            "depth": {"type": "string",
                                      "enum": ["middle", "front", "behind"]}
                        },
                        "required": ["points"]
                    }
                },
                "material": {"type": "string", "description": "For plates without their own"},
                "check_only": {"type": "boolean", "default": False,
                               "description": "Check the list without changing the model"},
                "remove_batch": {
                    "type": "string",
                    "description": "Instead of creating, delete the plates of this batch"
                }
            }
        }
    ),
    Tool(
        name="modify_elements",
        description="CHANGES THE MODEL. Change the profile, material, name, class or finish "
                   "of the selected parts. Give at least one.",
        inputSchema={
            "type": "object",
            "properties": {
                "profile": {"type": "string",
                            "description": "e.g. HEA300, or PL12 for plates"},
                "material": {"type": "string"},
                "name": {"type": "string"},
                "class": {"type": "string"},
                "finish": {"type": "string"}
            }
        }
    ),
    Tool(
        name="move_elements",
        description="CHANGES THE MODEL. Move the selected parts by an offset in model "
                   "millimetres.",
        inputSchema={
            "type": "object",
            "properties": {
                "offset": {"type": "array", "items": {"type": "number"},
                           "description": "[x, y, z] in mm"}
            },
            "required": ["offset"]
        }
    ),
    Tool(
        name="copy_elements",
        description="CHANGES THE MODEL. Copy the selected parts by an offset in model "
                   "millimetres, once or several times in a row. The copies are left "
                   "selected.",
        inputSchema={
            "type": "object",
            "properties": {
                "offset": {"type": "array", "items": {"type": "number"},
                           "description": "[x, y, z] in mm from one copy to the next"},
                "copies": {"type": "integer", "default": 1, "minimum": 1, "maximum": 100}
            },
            "required": ["offset"]
        }
    ),
    Tool(
        name="mirror_elements",
        description="CHANGES THE MODEL. Mirror the selected parts about the upright plane "
                   "through a line in plan. Makes mirrored copies unless copy is false.",
        inputSchema={
            "type": "object",
            "properties": {
                "line": {
                    "type": "array",
                    "items": {"type": "array", "items": {"type": "number"}},
                    "description": "Two [x, y] points in model mm"
                },
                "copy": {"type": "boolean", "default": True,
                         "description": "Keep the originals"}
            },
            "required": ["line"]
        }
    ),
    Tool(
        name="delete_elements",
        description="CHANGES THE MODEL. Delete the selected parts. Without confirm it only "
                   "lists what would be deleted; show the user that list and set confirm "
                   "once they agree.",
        inputSchema={
            "type": "object",
            "properties": {
                "confirm": {"type": "boolean", "default": False}
            }
        }
    ),
    Tool(
        name="run_numbering",
        description="CHANGES THE MODEL. Run Tekla numbering, which gives parts and "
                   "assemblies their position marks. Numbers everything that has changed, "
                   "or only the whole series of the selected parts. Tekla saves the model "
                   "when it numbers, including other unsaved changes, and may open a "
                   "Numbering window: ask the user to press Save numbers there before "
                   "anything else is changed.",
        inputSchema={
            "type": "object",
            "properties": {
                "selected_only": {
                    "type": "boolean",
                    "description": "Number only the series of the selected parts",
                    "default": False
                }
            }
        }
    ),
    Tool(
        name="list_drawings",
        description="List the drawings in the model: type, label, mark, name and whether "
                   "each is up to date.",
        inputSchema={"type": "object", "properties": {"drawing_type": DRAWING_TYPE}}
    ),
    Tool(
        name="create_drawings",
        description="CHANGES THE MODEL. Create drawings. single_part and assembly draw the "
                   "selected parts, one drawing per position number, and need numbering to "
                   "be up to date (run_numbering). general_arrangement makes one drawing "
                   "with plan and elevation views of the whole model, or of the space the "
                   "selected parts take up. No drawing may be open in Tekla. Save the model "
                   "afterwards to keep them.",
        inputSchema={
            "type": "object",
            "properties": {
                "drawing_type": DRAWING_TYPE,
                "attributes": {
                    "type": "string",
                    "description": "Name of saved drawing properties",
                    "default": "standard"
                },
                "name": {
                    "type": "string",
                    "description": "General arrangement only: the drawing's name",
                    "default": "GA"
                },
                "views": {
                    "type": "array",
                    "items": {"type": "string", "enum": ["plan", "front", "side"]},
                    "description": "General arrangement only; all three if left out"
                },
                "scale": {
                    "type": "number",
                    "description": "General arrangement only: 50 means 1:50; leave out to "
                                   "fit the model"
                },
                "sheet_size": {
                    "type": "string",
                    "enum": list(drawings.SHEET_SIZES),
                    "description": "General arrangement only: the sheet, landscape; leave "
                                   "out for the size in the drawing properties"
                },
                "selected_only": {
                    "type": "boolean",
                    "description": "General arrangement only: cover the selected parts",
                    "default": False
                }
            },
            "required": ["drawing_type"]
        }
    ),
    Tool(
        name="add_report_to_drawing",
        description="CHANGES A DRAWING. Draw a report as a table on a drawing sheet, such "
                   "as the material summary on a general arrangement, and save the drawing. "
                   "Replaces the table it drew before from the same report. No drawing may "
                   "be open in Tekla.",
        inputSchema={
            "type": "object",
            "properties": {
                "drawing": {
                    "type": "string",
                    "description": "Mark, name or label from list_drawings; leave out for "
                                   "the only general arrangement"
                },
                "report": {
                    "type": "string",
                    "description": "Report template in the model folder that writes an HTML "
                                   "table (.xls.rpt); leave out for the material summary"
                },
                "corner": {
                    "type": "string",
                    "enum": list(drawings.CORNERS),
                    "default": "top_right"
                }
            }
        }
    ),
    Tool(
        name="print_drawings",
        description="Print drawings to PDF files, one each and true to scale, in the folder "
                   "the model's Print drawings dialog uses, or PlotFiles if it has saved "
                   "none. Returns each file's path, page size and scale, and why any drawing "
                   "was not printed. Prints every drawing unless some are named or a type is "
                   "given. No drawing may be open in Tekla.",
        inputSchema={
            "type": "object",
            "properties": {
                "drawings": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Marks (P1, A1), names or labels from list_drawings"
                },
                "drawing_type": DRAWING_TYPE,
                "paper_size": {
                    "type": "string",
                    "enum": ["Auto", "A0", "A1", "A2", "A3", "A4", "A5"],
                    "description": "Auto is the smallest A size that holds the sheet at full "
                                   "size. A drawing too big for the paper asked for is "
                                   "shrunk, so it is no longer to scale.",
                    "default": "Auto"
                },
                "color": {
                    "type": "string",
                    "enum": ["BlackAndWhite", "GreyScale", "Color"],
                    "default": "BlackAndWhite"
                },
                "overwrite": {
                    "type": "boolean",
                    "description": "Replace PDF files that already exist",
                    "default": False
                }
            }
        }
    ),
    Tool(
        name="create_connection",
        description="Connect parts with a Tekla system connection: one main part and one or "
                   "more secondary parts. Shear connection numbers: 146 shear plate simple "
                   "(fin plate), 147 welded to top flange, 149 welded to top flange S, "
                   "184 full depth, 141 clip angle, 143 two sided clip angle, 144 end plate, "
                   "142 two sided end plate.",
        inputSchema={
            "type": "object",
            "properties": {
                "component_number": {
                    "type": "integer",
                    "description": "Tekla component number, such as 146"
                },
                "main_part_guid": {
                    "type": "string",
                    "description": "GUID of the column or supporting beam"
                },
                "secondary_part_guids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 1,
                    "description": "GUIDs of the beams being connected (two for 142 and 143)"
                },
                "attributes_file": {
                    "type": "string",
                    "description": "Saved connection setting to use, such as 'standard'"
                }
            },
            "required": ["component_number", "main_part_guid", "secondary_part_guids"]
        }
    ),
    Tool(
        name="export_to_csv",
        description="Export a part list (GUID, name, profile, material, class, length, weight) "
                   "to CSV, plus a second _totals.csv with totals per steel section and plate "
                   "thickness. Exports the selected parts unless whole_model is true. "
                   "Bolts and welds are not parts and are not listed.",
        inputSchema={"type": "object", "properties": EXPORT_ARGUMENTS}
    ),
    Tool(
        name="export_to_xlsx",
        description="Export a part list to an Excel workbook with sheets for the parts, steel "
                   "section totals, plate thickness totals and a material summary. "
                   "Exports the selected parts unless whole_model is true.",
        inputSchema={"type": "object", "properties": EXPORT_ARGUMENTS}
    ),
    Tool(
        name="export_to_step",
        description="Export part geometry to a STEP (AP214) file, one named solid per part, "
                   "in global coordinates (mm), with cuts and holes. Built from the part "
                   "solids, not by Tekla's own STEP exporter; bolts, welds and reinforcement "
                   "are left out. Exports the selected parts unless whole_model is true.",
        inputSchema={"type": "object", "properties": EXPORT_ARGUMENTS}
    ),
    Tool(
        name="export_to_ifc",
        description="Export to IFC4 (Reference View) with Tekla's own IFC exporter, including "
                   "bolts, welds, assemblies and weights. Exports what is selected in Tekla "
                   "unless whole_model is true. Tekla also writes its export log (.htm, "
                   "ifc4export.js) and a part report beside the file.",
        inputSchema={"type": "object", "properties": EXPORT_ARGUMENTS}
    ),
    Tool(
        name="generate_reports",
        description="Generate Tekla reports from the report templates (.rpt) in the model "
                   "folder into the model's Reports folder. Runs every template unless some "
                   "are named, and reports on the whole model unless selected_only is true. "
                   "A report with the same name is replaced.",
        inputSchema={
            "type": "object",
            "properties": {
                "templates": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Template names, with or without .rpt; leave out for all"
                },
                "selected_only": {
                    "type": "boolean",
                    "description": "Report on the objects selected in Tekla only",
                    "default": False
                }
            }
        }
    ),
    tool("place_cad_file",
         "CHANGES THE MODEL OR A DRAWING. Place a DWG or DXF file as a background: in the "
         "model as a reference model, or in a view of a drawing at the view's scale. The "
         "file's 0,0 goes to the point x, y, z of the model, so a file whose origin is on "
         "the grid lines up with it. For a drawing, no drawing may be open in Tekla, and "
         "the file must be DXF or a simple DWG.",
         {"path": {"type": "string", "description": "Full path of the .dxf or .dwg file"},
          "target": {"type": "string", "enum": ["model", "drawing"]},
          "x": {"type": "number", "default": 0, "description": "Model millimetres"},
          "y": {"type": "number", "default": 0},
          "z": {"type": "number", "default": 0},
          "scale": {"type": "number", "default": 1,
                    "description": "Millimetres for each unit in the file: 1 if it is drawn in "
                                   "millimetres, 1000 for metres. Not the drawing's scale"},
          "drawing": {"type": "string",
                      "description": "Drawing only: its mark, name or label from "
                                     "list_drawings; can be left out if the model has one "
                                     "general arrangement"},
          "view": {"type": "string",
                   "description": "Drawing only: the view's name, such as PLAN; can be left out "
                                  "if there is one plan view"},
          "center_on_sheet": {"type": "boolean", "default": False,
                              "description": "Drawing only: move the view so that the file is "
                                             "in the middle of the sheet"},
          "replace": {"type": "boolean", "default": False,
                      "description": "Take out the same file where it was placed before"}},
         required=["path", "target"]),
    tool("remove_cad_file",
         "CHANGES THE MODEL OR A DRAWING. Take out a DWG or DXF that was placed as a "
         "background: a reference model in the model (of any file type), or the file in the "
         "views of a drawing. Without confirm it only lists what it would take out; without "
         "file it lists everything there. The file itself stays on disk. For a drawing, no "
         "drawing may be open in Tekla.",
         {"target": {"type": "string", "enum": ["model", "drawing"]},
          "file": {"type": "string",
                   "description": "The placed file's name, such as Plan.dxf, or its full path"},
          "drawing": {"type": "string",
                      "description": "Drawing only: its mark, name or label from "
                                     "list_drawings; can be left out if the model has one "
                                     "general arrangement"},
          "view": {"type": "string",
                   "description": "Drawing only: the view's name; every view if left out"},
          "confirm": {"type": "boolean", "default": False,
                      "description": "Set to true to take it out"}},
         required=["target"]),
    tool("export_pdf_to_cad",
         "Convert a PDF drawing to a DXF or DWG file (does not change the model). Lines, "
         "arcs, circles, fills and texts become CAD entities on layers named after their "
         "colour and line width; pictures and scans cannot be converted. Saved in the model "
         "folder's Exports folder, or beside the PDF if no model is open. Sizes are paper "
         "millimetres unless scale is given; the reply lists the scales written on the "
         "sheet. The result can be read with read_drawing_geometry.",
         {"path": {"type": "string", "description": "Full path of the .pdf file"},
          "format": {"type": "string", "enum": list(pdf_to_cad.FORMATS), "default": "dxf"},
          "scale": {"type": "number", "default": 1,
                    "description": "Drawing scale, to get real sizes: 50 for 1:50. Sheets "
                                   "are often printed a little off scale, so check a known "
                                   "dimension and correct this, such as 48.36"},
          "pages": {"type": "array", "items": {"type": "integer"},
                    "description": "Page numbers from 1. All pages if left out; needed for "
                                   f"a PDF of more than {pdf_to_cad.MAX_PAGES} pages."},
          "rotate": {"type": "integer", "enum": [0, 90, 180, 270],
                     "description": "Degrees to turn the pages anticlockwise. If left out, a "
                                    "sheet whose lettering runs sideways is turned upright"},
          "separate_files": {"type": "boolean", "default": False,
                             "description": "One file per page, instead of the pages side "
                                            "by side in one file"},
          "file_path": {"type": "string",
                        "description": "File name to use, inside the folder it is saved in; "
                                       "leave out for the PDF's name"},
          "overwrite": EXPORT_ARGUMENTS["overwrite"]},
         ["path"]),
    tool("create_bolts",
         "CHANGES THE MODEL. Create a BoltArray, BoltCircle or BoltXYList joining a main "
         "part to secondary part(s) (or bolt holes when bolt=false). Positions are model "
         "coordinates in mm. Nothing is kept if the bolts miss a part.",
         {"bolt_type": {"type": "string", "enum": list(detailing.BOLT_TYPES), "default": "array"},
          "main_part_guid": {"type": "string"},
          "secondary_part_guids": {"type": "array", "items": {"type": "string"}},
          "first_position": {"type": "array", "items": {"type": "number"}},
          "second_position": {"type": "array", "items": {"type": "number"},
                              "description": "Gives the direction of dist_x"},
          "rotation": {"type": "string", "enum": list(detailing.ROTATIONS), "default": "front",
                       "description": "Which way the bolts point, turned about the line from "
                                      "first_position to second_position"},
          "bolt_size": {"type": "number", "default": 20.0},
          "bolt_standard": {"type": "string",
                            "description": "From the bolt catalog; see query_catalogs_and_settings"},
          "cut_length": {"type": "number", "default": 100.0,
           "description": "Tekla looks for the plates half this far to each side of the bolt plane"},
          "tolerance": {"type": "number", "default": 2.0},
          "bolt": {"type": "boolean", "default": True},
          "site_or_workshop": {"type": "string", "enum": ["site", "workshop"], "default": "site"},
          "hole_type": {"type": "string", "enum": list(detailing.HOLE_TYPES)},
          "slotted_x": {"type": "number"},
          "slotted_y": {"type": "number"},
          "dist_x": {"type": "array", "items": {"type": "number"}},
          "dist_y": {"type": "array", "items": {"type": "number"}},
          "diameter": {"type": "number"},
          "number_of_bolts": {"type": "integer"}},
         required=["main_part_guid", "first_position", "second_position", "bolt_standard"]),
    tool("create_welds",
         "CHANGES THE MODEL. Create a Weld or PolygonWeld between two parts.",
         {"main_part_guid": {"type": "string"},
          "secondary_part_guid": {"type": "string"},
          "size_above": {"type": "number", "default": 6.0},
          "size_below": {"type": "number", "default": 0.0},
          "type_above": {"type": "string", "enum": list(detailing.WELD_TYPES), "default": "fillet"},
          "type_below": {"type": "string", "enum": list(detailing.WELD_TYPES), "default": "none"},
          "shop_weld": {"type": "boolean", "default": True},
          "around_weld": {"type": "boolean", "default": False},
          "intermittent_type": {"type": "string", "enum": list(detailing.INTERMITTENT_TYPES),
           "description": "chain if pitch_above is given, otherwise continuous"},
          "length_above": {"type": "number"},
          "pitch_above": {"type": "number"},
          "polygon_points": {"type": "array", "items": {"type": "array", "items": {"type": "number"}}}},
         required=["main_part_guid", "secondary_part_guid"]),
    tool("detail_parts",
         "CHANGES THE MODEL. Apply fitting, cut_plane, edge_chamfer, surface_treatment, "
         "combine, split or convert_to_item to parts. fitting and cut_plane take part_guid or "
         "the selected parts: cut_plane removes the side that axis_x cross axis_y points to, "
         "fitting trims the nearer end to the plane. combine "
         "joins two beams in line and removes the second. split takes a point for beams or, "
         "for plates, a polygon around the piece to split off. surface_treatment points lie on "
         "a face of the part. convert_to_item also adds a shape to the shape catalog.",
         {"operation": {"type": "string", "enum": list(detailing.DETAIL_OPERATIONS)},
          "part_guid": {"type": "string"},
          "part1_guid": {"type": "string"},
          "part2_guid": {"type": "string"},
          "origin": {"type": "array", "items": {"type": "number"}},
          "axis_x": {"type": "array", "items": {"type": "number"}},
          "axis_y": {"type": "array", "items": {"type": "number"}},
          "first_end": {"type": "array", "items": {"type": "number"}},
          "second_end": {"type": "array", "items": {"type": "number"}},
          "chamfer_x": {"type": "number", "default": 10.0},
          "chamfer_y": {"type": "number", "default": 10.0},
          "chamfer_type": {"type": "string", "enum": list(detailing.CHAMFER_TYPES), "default": "line"},
          "points": {"type": "array", "items": {"type": "array", "items": {"type": "number"}}},
          "point": {"type": "array", "items": {"type": "number"}},
          "polygon": {"type": "array", "items": {"type": "array", "items": {"type": "number"}}},
          "name": {"type": "string"},
          "material": {"type": "string"},
          "thickness": {"type": "number"},
          "type_name": {"type": "string"},
          "class": {"type": "string"}},
         required=["operation"]),
    tool("create_advanced_parts",
         "CHANGES THE MODEL. Create spiral_beam, bent_plate, lofted_plate, brep_item or "
         "construction objects (line, plane, circle, arc, point). bent_plate joins two plates "
         "into one. For beams along a curve or with bends use create_curved_beams.",
         {"kind": {"type": "string", "enum": list(detailing.ADVANCED_PART_KINDS)},
          "points": {"type": "array"},
          "point": {"type": "array", "items": {"type": "number"}},
          "start_point": {"type": "array", "items": {"type": "number"}},
          "end_point": {"type": "array", "items": {"type": "number"}},
          "axis_base_point": {"type": "array", "items": {"type": "number"}},
          "axis_up_point": {"type": "array", "items": {"type": "number"}},
          "origin": {"type": "array", "items": {"type": "number"}},
          "axis_x": {"type": "array", "items": {"type": "number"}},
          "axis_y": {"type": "array", "items": {"type": "number"}},
          "total_rise": {"type": "number"},
          "rotation_angle": {"type": "number"},
          "twist_start": {"type": "number"},
          "twist_end": {"type": "number"},
          "part1_guid": {"type": "string"},
          "part2_guid": {"type": "string"},
          "radius": {"type": "number"},
          "curves": {"type": "array"},
          "profile": {"type": "string"},
          "shape_name": {"type": "string"},
          "thickness": {"type": "number"},
          "material": {"type": "string"},
          "name": {"type": "string"},
          "class": {"type": "string"},
          "is_magnetic": {"type": "boolean", "default": False},
          "extension": {"type": "number"}},
         required=["kind"]),
    tool("manage_assemblies",
         "CHANGES THE MODEL (except inspect). Inspect or modify assemblies and cast units "
         "(add/remove parts, set main part, add sub-assemblies, set cast_unit_type).",
         {"action": {"type": "string", "enum": list(detailing.ASSEMBLY_ACTIONS)},
          "part_guid": {"type": "string"},
          "target_guids": {"type": "array", "items": {"type": "string"}},
          "cast_unit_type": {"type": "string", "enum": ["precast", "cast_in_place"]}},
         required=["action"]),
    tool("create_reinforcement",
         "CHANGES THE MODEL. Create a single_bar, rebar_group, rebar_mesh, rebar_strand, "
         "rebar_splice or rebar_set in a concrete part. Nothing is kept if Tekla cannot "
         "build the bars.",
         {"kind": {"type": "string", "enum": list(concrete.REBAR_KINDS)},
          "father_guid": {"type": "string"},
          "grade": {"type": "string", "description": "From the rebar catalog, such as Fe500. "
                    "Not needed with catalog_name"},
          "size": {"type": "string", "default": "12"},
          "name": {"type": "string"},
          "class": {"type": "integer", "default": 3},
          "from_plane_offset": {"type": "number"},
          "on_plane_offsets": {"type": "array", "items": {"type": "number"}},
          "radius_values": {"type": "array", "items": {"type": "number"},
                            "description": "Bending radius; from the catalog if left out"},
          "points": {"type": "array", "items": {"type": "array", "items": {"type": "number"}}},
          "polygon": {"type": "array", "items": {"type": "array", "items": {"type": "number"}}},
          "polygons": {"type": "array"},
          "start_point": {"type": "array", "items": {"type": "number"}},
          "end_point": {"type": "array", "items": {"type": "number"}},
          "spacings": {"type": "array", "items": {"type": "number"}},
          "spacing": {"type": "number", "default": 200.0},
          "spacing_type": {"type": "string", "enum": list(concrete.SPACING_TYPES)},
          "stirrup_type": {"type": "string", "enum": list(concrete.STIRRUP_TYPES)},
          "catalog_name": {"type": "string", "description": "A mesh from the mesh catalog"},
          "longitudinal_size": {"type": "string"},
          "cross_size": {"type": "string"},
          "longitudinal_distances": {"type": "array", "items": {"type": "number"},
           "description": "Mesh only, mm. One distance fills the mesh; several are laid once each, in order"},
          "cross_distances": {"type": "array", "items": {"type": "number"},
           "description": "Mesh only, mm. Same as longitudinal_distances, for the bars across"},
          "patterns": {"type": "array", "items": {"type": "array", "items": {"type": "number"}},
                       "description": "Where the strands are in the cross-section"},
          "pull_per_strand": {"type": "number"},
          "rebar_group1_guid": {"type": "string"},
          "rebar_group2_guid": {"type": "string"},
          "lap_length": {"type": "number"},
          "clearance": {"type": "number"},
          "leg_faces": {"type": "array"},
          "guideline_points": {"type": "array", "items": {"type": "array", "items": {"type": "number"}}}},
         required=["kind"]),
    tool("list_reinforcement",
         "List reinforcement objects (single bars, groups, meshes, strands, rebar sets) in "
         "the model or attached to selected parts.",
         {"selected_only": {"type": "boolean", "default": False},
          "kind": {"type": "string", "enum": list(concrete.LIST_REBAR_KINDS)},
          "limit": {"type": "integer", "default": 100}}),
    tool("manage_pours",
         "CHANGES THE MODEL (except status and lists). Check pour management status, list "
         "pours/pour units/pour breaks, create pour breaks, calculate pour units or "
         "add/remove objects from pour units.",
         {"action": {"type": "string", "enum": list(concrete.POUR_ACTIONS)},
          "points": {"type": "array", "items": {"type": "array", "items": {"type": "number"}}},
          "pour_unit_guid": {"type": "string"},
          "object_guids": {"type": "array", "items": {"type": "string"}}},
         required=["action"]),
    tool("run_clash_check",
         "Run Tekla's clash checker on the currently selected objects (select at least 2) "
         "and return detected clashes.",
         {"timeout_seconds": {"type": "number", "default": 30.0},
          "limit": {"type": "integer", "default": 100}}),
    tool("manage_visualization",
         "Control temporary colors, transparency, visibility, view list/representation, "
         "clip planes and temporary graphics.",
         {"action": {"type": "string", "enum": list(workspace.VIS_ACTIONS)},
          "rgb": {"type": "array", "items": {"type": "number"}},
          "alpha": {"type": "number", "default": 1.0},
          "whole_model": {"type": "boolean", "default": False},
          "selected_only": {"type": "boolean", "default": False},
          "transparency": {"type": "string", "enum": list(workspace.TRANSPARENCY_MODES)},
          "view_name": {"type": "string"},
          "representation": {"type": "string"},
          "location": {"type": "array", "items": {"type": "number"}},
          "up_vector": {"type": "array", "items": {"type": "number"}},
          "graphics_type": {"type": "string", "enum": ["line", "polyline", "text"]},
          "points": {"type": "array", "items": {"type": "array", "items": {"type": "number"}}},
          "text": {"type": "string"},
          "width": {"type": "integer", "default": 2},
          "graphics_ids": {"type": "array", "items": {"type": "integer"}}},
         required=["action"]),
    tool("manage_model_workspace",
         "CHANGES THE MODEL (except get_ and list_ actions). Read or update ProjectInfo, "
         "save the model (confirm=true), get/set/reset the work plane, manage base points or "
         "inspect model modification history.",
         {"action": {"type": "string", "enum": list(workspace.WORKSPACE_ACTIONS)},
          "fields": {"type": "object", "additionalProperties": True},
          "comment": {"type": "string"},
          "user": {"type": "string"},
          "origin": {"type": "array", "items": {"type": "number"}},
          "axis_x": {"type": "array", "items": {"type": "number"}},
          "axis_y": {"type": "array", "items": {"type": "number"}},
          "name": {"type": "string"},
          "description": {"type": "string"},
          "coordinate_system": {"type": "string"},
          "north_south": {"type": "number"},
          "east_west": {"type": "number"},
          "elevation": {"type": "number"},
          "angle_to_north": {"type": "number", "description": "In radians, as Tekla keeps it"},
          "location_in_model": {"type": "array", "items": {"type": "number"}},
          "confirm": {"type": "boolean", "default": False}},
         required=["action"]),
    tool("query_catalogs_and_settings",
         "Query Tekla catalogs (profiles, materials, bolts, rebars, meshes, shapes, "
         "components, finishes, printers, user_properties), advanced options or Tekla info.",
         {"catalog": {"type": "string", "enum": list(workspace.CATALOG_KINDS)},
          "search": {"type": "string"},
          "limit": {"type": "integer", "default": 50},
          "option_name": {"type": "string"}},
         required=["catalog"]),
    tool("manage_drawings",
         "CHANGES DRAWINGS. Update, lock/unlock, freeze/unfreeze, mark ready for issue, "
         "issue/unissue, rename, delete (requires confirm=true) or create cast-unit "
         "drawings from the selection.",
         {"action": {"type": "string", "enum": list(drawing_ops.MANAGE_ACTIONS)},
          "drawings": {"type": "array", "items": {"type": "string"}},
          "name": {"type": "string"},
          "title1": {"type": "string"},
          "title2": {"type": "string"},
          "title3": {"type": "string"},
          "attributes": {"type": "string", "default": "standard"},
          "confirm": {"type": "boolean", "default": False}},
         required=["action"]),
    tool("annotate_drawing",
         "CHANGES A DRAWING (except list_views). List views, add text, symbols, clouds, "
         "level marks, straight dimensions or part marks, or merge/split marks. Points are in "
         "the coordinates of the view, or of the sheet if no view is given. No drawing may be "
         "open in Tekla.",
         {"action": {"type": "string", "enum": list(drawing_ops.ANNOTATE_ACTIONS)},
          "drawing": {"type": "string"},
          "view": {"type": "string", "description": "Name, or the number list_views shows"},
          "point": {"type": "array", "items": {"type": "number"}},
          "points": {"type": "array", "items": {"type": "array", "items": {"type": "number"}}},
          "text": {"type": "string"},
          "text_height": {"type": "number"},
          "color": {"type": "string"},
          "symbol_file": {"type": "string", "default": "xsteel"},
          "symbol_index": {"type": "integer", "default": 0},
          "insertion_point": {"type": "array", "items": {"type": "number"}},
          "base_point": {"type": "array", "items": {"type": "number"}},
          "up_direction": {"type": "array", "items": {"type": "number"}},
          "distance": {"type": "number", "default": 15.0},
          "part_guids": {"type": "array", "items": {"type": "string"}}},
         required=["action"]),
    tool("sketch_in_drawing",
         "CHANGES A DRAWING. Insert 2D sketch objects (line, polyline, rectangle, circle, "
         "arc, polygon) into a drawing view or sheet, in its own coordinates. No drawing may "
         "be open in Tekla.",
         {"drawing": {"type": "string"},
          "view": {"type": "string", "description": "Name, or the number list_views shows"},
          "shapes": {"type": "array", "items": {"type": "object"},
                     "description": "Each has a type and: line start, end; polyline or "
                                    "polygon points; rectangle start with end or width, height; "
                                    "circle center, radius; arc start, end with point_on_arc, "
                                    "or with radius for the short arc on the left going from "
                                    "start to end (negative for the long one); and maybe a "
                                    "color"}},
         required=["shapes"]),
    tool("export_fabrication_and_model",
         "Export native Tekla fabrication/model formats into the model's Exports folder: "
         "nc (DSTV), mis (DSTV/KISS/EJE/EPC/STEEL2000) or dgn. nc and mis need "
         "numbered parts. For IFC use export_to_ifc.",
         {"format": {"type": "string", "enum": list(fabrication_exports.FORMATS)},
          "file_path": EXPORT_ARGUMENTS["file_path"],
          "whole_model": EXPORT_ARGUMENTS["whole_model"],
          "overwrite": EXPORT_ARGUMENTS["overwrite"],
          "mis_type": {"type": "string", "enum": list(fabrication_exports.MIS_TYPES), "default": "kiss"},
          "nc_settings": {"type": "string", "default": "DSTV",
                          "description": "NC settings in Tekla, such as DSTV or Plate NC"},
          "base_point_mode": {"type": "string", "enum": list(fabrication_exports.BASE_POINT_MODES),
                              "default": "global", "description": "Only for dgn"},
          "base_point_guid": {"type": "string", "default": ""}},
         required=["format"]),
    tool("manage_phases",
         "CHANGES THE MODEL (except list). List, create, modify, assign phases to selected objects or set the current phase.",
         {"action": {"type": "string", "enum": list(project_planning.PHASE_ACTIONS)},
          "phase_number": {"type": "integer"},
          "phase_name": {"type": "string"},
          "phase_comment": {"type": "string"}},
         required=["action"]),
    tool("manage_tasks",
         "CHANGES THE MODEL (except list actions). Manage Task Manager tasks, worktypes, "
         "dependencies and selected-object assignments.",
         {"action": {"type": "string", "enum": list(project_planning.TASK_ACTIONS)},
          "task_guid": {"type": "string"},
          "name": {"type": "string"},
          "description": {"type": "string"},
          "planned_start": {"type": "string", "description": "ISO date YYYY-MM-DD"},
          "planned_end": {"type": "string", "description": "ISO date YYYY-MM-DD"},
          "actual_start": {"type": "string", "description": "ISO date YYYY-MM-DD"},
          "actual_end": {"type": "string", "description": "ISO date YYYY-MM-DD"},
          "completeness": {"type": "integer", "minimum": 0, "maximum": 100},
          "critical": {"type": "boolean"},
          "secondary_task_guid": {"type": "string"},
          "dependency_type": {"type": "string", "enum": list(project_planning.DEPENDENCY_TYPES),
                              "default": "finish_to_start"},
          "lag": {"type": "integer"},
          "confirm": {"type": "boolean", "default": False}},
         required=["action"]),
    tool("manage_reference_models",
         "CHANGES THE MODEL (except list and get_ actions). List, insert, modify, refresh, "
         "delete (confirm=true), manage revisions or list children of Tekla reference models, "
         "such as IFC files. To place or remove a DWG or DXF use place_cad_file and "
         "remove_cad_file.",
         {"action": {"type": "string", "enum": list(collaboration.REF_ACTIONS)},
          "guid": {"type": "string"},
          "path": {"type": "string", "description": "Full path of the reference model file"},
          "position": {"type": "array", "items": {"type": "number"}},
          "scale": {"type": "number", "default": 1.0},
          "visibility": {"type": "boolean"},
          "revision_id": {"type": "integer"},
          "limit": {"type": "integer", "default": 100},
          "confirm": {"type": "boolean", "default": False}},
         required=["action"]),
    tool("manage_point_clouds",
         "CHANGES THE MODEL (except list). List, attach, detach (confirm=true) or control visibility of point clouds.",
         {"action": {"type": "string", "enum": list(collaboration.POINT_CLOUD_ACTIONS)},
          "guid": {"type": "string"},
          "path": {"type": "string", "description": "Full local path of the point cloud file"},
          "scale": {"type": "number", "default": 1.0},
          "offset": {"type": "array", "items": {"type": "number"}},
          "rotation_z": {"type": "number", "default": 0.0},
          "visible": {"type": "boolean"},
          "view_name": {"type": "string"},
          "confirm": {"type": "boolean", "default": False}},
         required=["action"]),
    tool("manage_model_sharing",
         "CHANGES A MODEL OTHER PEOPLE SHARE (except status). Tekla Model Sharing: check "
         "status, read in, write out, create baseline, reserve or release next write-out. "
         "All but status need confirm=true.",
         {"action": {"type": "string", "enum": list(collaboration.SHARING_ACTIONS)},
          "comment": {"type": "string"},
          "code": {"type": "string"},
          "confirm": {"type": "boolean", "default": False}},
         required=["action"]),
    tool("manage_loads",
         "CHANGES THE MODEL. List, create or delete (confirm=true) load groups and point, "
         "line, area, uniform or temperature loads.",
         {"action": {"type": "string", "enum": list(analysis.LOAD_ACTIONS)},
          "group_name": {"type": "string"},
          "group_type": {"type": "string", "default": "EUROCODE_PERMANENT_LOAD"},
          "father_guid": {"type": "string"},
          "position": {"type": "array", "items": {"type": "number"}},
          "position1": {"type": "array", "items": {"type": "number"}},
          "position2": {"type": "array", "items": {"type": "number"}},
          "position3": {"type": "array", "items": {"type": "number"}},
          "polygon": {"type": "array", "items": {"type": "array", "items": {"type": "number"}}},
          "force": {"type": "array", "items": {"type": "number"}},
          "p1": {"type": "array", "items": {"type": "number"}},
          "p2": {"type": "array", "items": {"type": "number"}},
          "p3": {"type": "array", "items": {"type": "number"}},
          "moment": {"type": "array", "items": {"type": "number"}},
          "temp_change": {"type": "number"},
          "temp_diff_top_bottom": {"type": "number"},
          "temp_diff_side_to_side": {"type": "number"},
          "guids": {"type": "array", "items": {"type": "string"}},
          "confirm": {"type": "boolean", "default": False}},
         required=["action"]),
    tool("manage_analysis_models",
         "CHANGES THE MODEL (except list_ and get_ actions). Inspect and update structural "
         "analysis models, parts, nodes and load combinations.",
         {"action": {"type": "string", "enum": list(analysis.ANALYSIS_ACTIONS)},
          "model_name": {"type": "string"},
          "limit": {"type": "integer", "default": 100}},
         required=["action"])
]


async def put_components(args: Dict[str, Any]) -> str:
    number = int(args["component_number"])
    name = args.get("component_name") or f"Component {number}"
    selected = tekla.get_selected_objects()
    if not selected:
        return NOTHING_SELECTED

    statuses, empty, skipped = [], 0, set()
    for part in selected:
        try:
            built = tekla.insert_detail(part, number, name, args.get("at", "start"),
                                        args.get("attributes_file"),
                                        args.get("custom_attributes"))
        except ValueError as error:
            skipped.add(str(error))
            continue
        if built:
            statuses.append(built["status"])
        else:
            empty += 1

    lines = [f"Put component {number} on {len(statuses)} of {len(selected)} "
             "selected object(s)."]
    lines += [f"Tekla reports {status.upper()} status on {statuses.count(status)}: "
              "check them."
              for status in ("warning", "error") if status in statuses]
    if empty:
        lines.append(f"It built nothing on {empty}, so it was removed there: the number "
                     "may not suit the part, or may not be a one-part detail.")
    if skipped:
        lines.append("Skipped some: " + " ".join(sorted(skipped)))
    return " ".join(lines)


async def remove_components(args: Dict[str, Any]) -> str:
    selected = tekla.get_selected_objects()
    if not selected:
        return NOTHING_SELECTED
    number = args.get("component_number")
    removed, others = tekla.remove_components(
        selected, args.get("component_name"), None if number is None else int(number))
    if removed:
        return f"Removed {removed} component(s)."
    if others:
        return ("Nothing was removed. No component matched; the selection has: "
                + ", ".join(others) + ".")
    return "Nothing was removed. The selection has no components."


async def select_elements_by_filter(args: Dict[str, Any]) -> str:
    count = tekla.select_by_filter(args)
    if count:
        return f"Selected {count} parts matching filter criteria."
    return "No parts match those criteria. The current selection was not changed."


async def select_elements_by_guid(args: Dict[str, Any]) -> str:
    guids = args["guids"]
    count = tekla.select_by_guid(guids)
    if count:
        return f"Selected {count} of {len(guids)} elements by GUID."
    return "No elements found for those GUIDs. The current selection was not changed."


async def set_elements_udas(args: Dict[str, Any]) -> str:
    selected = tekla.get_selected_objects()
    if not selected:
        return NOTHING_SELECTED
    keep = args.get("keep_existing", False)
    outcomes = [tekla.set_user_defined_attribute(item, name, value, keep)
                for item in selected
                for name, value in args["attributes"].items()]

    reply = f"Set {outcomes.count(True)} value(s) on {len(selected)} element(s)."
    if None in outcomes:
        reply += f" Kept {outcomes.count(None)} existing value(s)."
    if False in outcomes:
        reply += f" Tekla refused {outcomes.count(False)}."
    return reply


async def get_elements_properties(args: Dict[str, Any]) -> str:
    selected = tekla.get_selected_objects()
    if not selected:
        return NOTHING_SELECTED
    rows = []
    for item in selected:
        row = tekla.part_properties(item)
        if args.get("include_custom_properties"):
            row["custom_properties"] = tekla.get_user_defined_attributes(item)
        rows.append(row)
    return json.dumps(rows, indent=1, default=str)


async def read_drawing_geometry(args: Dict[str, Any]) -> str:
    """The contents of a DWG or DXF, as JSON."""
    return drawing_import.read_geometry(args)


async def import_drawing_to_grid(args: Dict[str, Any]) -> str:
    """Plan grid lines and members from a drawing; create them if asked."""
    return drawing_import.import_to_grid(tekla, args)


def _planned(specs, line) -> str:
    """The first of the parts a check would create."""
    shown = "".join(f"\n  {line(spec)}" for spec in specs[:50])
    return shown + (f"\n  ...and {len(specs) - 50} more" if len(specs) > 50 else "")


def _listed(args: Dict[str, Any]) -> Dict[str, Any]:
    """The members, and the grid if any, given in the call or in a file."""
    data = {}
    if args.get("members_file"):
        with open(args["members_file"], encoding="utf-8") as handle:
            data = json.load(handle)
    data.update({key: args[key] for key in ("members", "grid", "material") if key in args})
    default = {"material": data["material"]} if data.get("material") else {}
    data["members"] = [{**default, **member} for member in data.get("members", [])]
    return data


async def create_steel_members(args: Dict[str, Any]) -> str:
    """Create, check or remove members from a list."""
    if args.get("remove_batch"):
        count = tekla.remove_members(args["remove_batch"])
        return f"Removed {count} member(s) of batch {args['remove_batch']}."

    data = _listed(args)
    result = tekla.create_members(
        data["members"], data.get("grid"), check_only=args.get("check_only", False),
        replace_grid=args.get("replace_grid", False))
    grid = " and a grid" if result["grid"] else ""
    if result["batch"] is None:
        return (f"Checked {result['members']} member(s){grid}: all can be created."
                + _planned(result.get("planned", []), lambda s: (
                    f"{s.get('name') or 'STEEL'}: {s['profile']} {s['material']} "
                    f"{list(s['start'])} -> {list(s['end'])}")))
    return (f"Created {result['members']} member(s){grid}. Batch: {result['batch']} "
            "(pass it as remove_batch to delete the members).")


def _curve(spec: Dict[str, Any]) -> str:
    """One curved beam of a checked list."""
    radii = ", ".join(dict.fromkeys(f"{radius:.1f}" for radius in spec["radii"]))
    ends = [[round(value, 1) for value in spec["corners"][end][0]] for end in (0, -1)]
    return (f"{spec.get('name') or 'STEEL'}: {spec['profile']} {spec['material']}, "
            f"{len(spec['radii'])} bend(s){f' of radius {radii}' if radii else ''}, length "
            f"{spec['length']:.1f}, {ends[0]} -> {ends[1]}")


async def create_curved_beams(args: Dict[str, Any]) -> str:
    """Create, check or remove curved beams."""
    if args.get("remove_batch"):
        count = tekla.remove_members(args["remove_batch"])
        return f"Removed {count} curved beam(s) of batch {args['remove_batch']}."

    result = curved_beams.create(tekla, _listed(args)["members"],
                                 args.get("check_only", False))
    if result["batch"] is None:
        return (f"Checked {result['members']} curved beam(s): the list is right. Nothing was "
                "created. Tekla can still refuse a bend that is too tight for its profile."
                + _planned(result["planned"], _curve))
    return (f"Created {result['members']} curved beam(s), {result['length'] / 1000:.3f} m "
            f"along the lines given. Batch: {result['batch']} (pass it as remove_batch "
            "to delete them). In reports Tekla gives the length of the inside of the curve, "
            "which is shorter.")


async def create_plates(args: Dict[str, Any]) -> str:
    """Create, check or remove plates and slabs."""
    if args.get("remove_batch"):
        count = tekla.remove_members(args["remove_batch"])
        return f"Removed {count} plate(s) of batch {args['remove_batch']}."

    default = {"material": args["material"]} if args.get("material") else {}
    plates = [{**default, **plate} for plate in args.get("plates", [])]
    result = tekla.create_plates(plates, check_only=args.get("check_only", False))
    if result["batch"] is None:
        return (f"Checked {result['plates']} plate(s): all can be created."
                + _planned(result.get("planned", []), lambda s: (
                    f"{s.get('name') or 'PLATE'}: {s.get('profile')} {s.get('material')} "
                    f"{s.get('points')}")))
    return (f"Created {result['plates']} plate(s). Batch: {result['batch']} "
            "(pass it as remove_batch to delete them).")


def _refused(result: Dict[str, int]) -> str:
    return f" Tekla refused {result['refused']}." if result["refused"] else ""


async def modify_elements(args: Dict[str, Any]) -> str:
    """Change properties of the selected parts."""
    result = tekla.modify_parts(
        {key: args.get(key) for key in ("profile", "material", "name", "class", "finish")})
    return f"Changed {result['changed']} part(s)." + _refused(result)


async def move_elements(args: Dict[str, Any]) -> str:
    """Move the selected parts."""
    result = tekla.move_parts(args["offset"])
    return f"Moved {result['moved']} part(s)." + _refused(result)


async def copy_elements(args: Dict[str, Any]) -> str:
    """Copy the selected parts."""
    result = tekla.copy_parts(args["offset"], args.get("copies", 1))
    return (f"Created {result['created']} copied part(s), now selected."
            + _refused(result))


async def mirror_elements(args: Dict[str, Any]) -> str:
    """Mirror the selected parts."""
    copy = args.get("copy", True)
    result = tekla.mirror_parts(args["line"], copy)
    if copy:
        return (f"Created {result['created']} mirrored part(s), now selected."
                + _refused(result))
    return f"Mirrored {result['moved']} part(s)." + _refused(result)


async def delete_elements(args: Dict[str, Any]) -> str:
    """Delete the selected parts, once confirmed."""
    if args.get("confirm") is not True:
        lines = tekla.describe_selected_parts()
        return ("Nothing was deleted. The selected parts are:\n"
                + "".join(f"  {line}\n" for line in lines)
                + "Call again with confirm set to true to delete them.")
    result = tekla.delete_parts()
    return f"Deleted {result['deleted']} part(s)." + _refused(result)


async def run_numbering(args: Dict[str, Any]) -> str:
    """Number the model, or the series of the selected parts."""
    selected_only = args.get("selected_only", False)
    result = tekla.run_numbering(selected_only)
    scope = "selected " if selected_only else ""
    if not result["ran"]:
        reply = f"Numbering of the {scope}parts is already up to date; nothing was run."
    else:
        reply = (f"Numbering finished for {result['parts']} {scope}part(s). If Tekla "
                 "shows its Numbering window, press Save numbers there before changing "
                 "anything else (it does so itself when the countdown ends). Its Cancel "
                 "button undoes the numbering AND every model change made since.")
    if result["unnumbered"]:
        reply += f" {result['unnumbered']} part(s) still have no number."
    return reply


async def list_drawings(args: Dict[str, Any]) -> str:
    """List the model's drawings."""
    found = drawings.list_drawings(tekla, args.get("drawing_type"))
    if not found:
        return "There are no drawings of that kind in the model."
    lines = [f"{len(found)} drawing(s):"]
    for d in found:
        title = f", title {d['title']!r}" if d["title"] else ""
        mark = f", mark {d['mark']}" if d["mark"] else ""
        lines.append(f"  {d['label']} ({d['type']}{mark}{title}): {d['status']}")
    return "\n".join(lines)


async def create_drawings(args: Dict[str, Any]) -> str:
    """Create single part, assembly or general arrangement drawings."""
    kind = args["drawing_type"]
    attributes = args.get("attributes", "standard")
    if kind == "general_arrangement":
        made = drawings.create_general_arrangement(
            tekla, args.get("name", "GA"), args.get("views"), args.get("scale"),
            attributes, args.get("selected_only", False), args.get("sheet_size"))
        return (f"Created general arrangement drawing {made['label']!r} at 1:{made['scale']:g} "
                f"with {', '.join(made['views'])} views, on a sheet of {made['sheet'][0]:g} x "
                f"{made['sheet'][1]:g} mm. Save the model to keep it.")

    result = drawings.create_part_drawings(tekla, kind, attributes)
    what = "single part" if kind == "single_part" else "assembly"
    reply = f"Created {len(result['created'])} {what} drawing(s)"
    reply += f": {', '.join(result['created'])}." if result["created"] else "."
    if result["existed"]:
        reply += f" Already had a drawing: {', '.join(result['existed'])}."
    if result["failed"]:
        reply += f" Tekla did not create: {', '.join(result['failed'])}."
    if result["created"]:
        reply += " Save the model to keep them."
    return reply


async def print_drawings(args: Dict[str, Any]) -> str:
    """Print drawings to PDF."""
    result = drawings.print_drawings(
        tekla, args.get("drawings"), args.get("drawing_type"),
        args.get("paper_size", "Auto"), args.get("color", "BlackAndWhite"),
        args.get("overwrite", False))
    asked = len(result["files"]) + len(result["failed"])
    reply = (f"Printed {len(result['files'])} of {asked} drawing(s) to PDF in "
             f"{result['folder']}\n")
    for path, size, scale in zip(result["files"], result["sizes"], result["scales"]):
        reply += f"  {path} ({size[0]} x {size[1]} mm"
        if printing.is_full_size(scale):
            reply += ", true to scale"
        elif scale:
            reply += f", {scale:.1%} of full size"
        reply += ")\n"
    if any(map(printing.is_full_size, result["scales"])):
        reply += ("On paper these keep their scale only if printed at 100% (actual size), "
                  "not fit to page.\n")
    if result["failed"]:
        reply += "Not printed:\n"
        reply += "".join(f"  {label}: {reason}\n" for label, reason in result["failed"])
    if result["warnings"]:
        reply += "".join(f"Warning, {warning}.\n" for warning in result["warnings"])
    if result["out_of_date"]:
        reply += f"Warning, not up to date: {', '.join(result['out_of_date'])}.\n"
    return reply


async def add_report_to_drawing(args: Dict[str, Any]) -> str:
    """Draw a report as a table on a drawing sheet."""
    made = drawings.add_report(tekla, args.get("drawing"), args.get("report"),
                               args.get("corner", "top_right"))
    reply = (f"Put {made['template']} on {made['label']} as a table of {made['rows']} "
             "rows and saved the drawing. It does not update itself: run this again "
             "after the model changes.")
    if made["replaced"]:
        reply += " The earlier table from this report was replaced."
    if made["overlaps"]:
        reply += (f" Warning: it covers part of {', '.join(made['overlaps'])}. "
                  "Try another corner, or move it in Tekla.")
    return reply


async def create_connection(args: Dict[str, Any]) -> str:
    """Connect secondary parts to a main part."""
    number = args["component_number"]
    connection = tekla.create_connection(
        number,
        args["main_part_guid"],
        args["secondary_part_guids"],
        args.get("attributes_file"),
    )

    outcome = {
        "ok": "Tekla reports it as OK.",
        "warning": "Tekla reports a WARNING: check it in the model.",
        "error": "Tekla reports that it FAILED (status error): it does not suit these "
                 "parts as they are. The failed connection is still in the model.",
    }.get(connection["status"],
          "Tekla gave no status for it: check it in the model.")

    return (f"Created connection {number} '{connection['name']}' "
            f"(GUID {connection['guid']}): {connection['parts']} part(s), "
            f"{connection['bolt_groups']} bolt group(s), "
            f"{connection['welds']} weld(s). {outcome}")


async def zoom_to_selection(args: Dict[str, Any]) -> str:
    """Zoom model views to the selected parts."""
    views = tekla.zoom_to_selection()
    return f"Zoomed {views} view(s) to the selected parts."


def _prepare_export(args: Dict[str, Any], extension: str):
    """The parts to export and the path to write them to."""
    parts = tekla.get_export_parts(args.get("whole_model", False))
    info = tekla.get_model_info()
    path = exporters.resolve_export_path(
        args.get("file_path"),
        export_dir=os.path.join(info["path"], "Exports"),
        default_stem=os.path.splitext(info["name"])[0],
        extension=extension,
        overwrite=args.get("overwrite", False),
    )
    return parts, path


def _part_list_summary(records, files: List[str]) -> str:
    """What was exported, for the reply to a part list export."""
    summary = f"Exported {len(records)} parts:\n"
    for _, kind, count, _, weight in exporters.material_totals(records):
        summary += f"  {kind}: {count} parts, {weight:,.2f} kg\n"
    no_weight = sum(r.weight is None for r in records)
    if no_weight:
        summary += f"Warning: {no_weight} parts have no weight; totals leave them out.\n"
    unknown = sorted({r.material for r in records if r.material_type == "Unknown"})
    if unknown:
        summary += ("Warning: not in the material catalog, so counted as neither steel "
                    f"nor concrete: {', '.join(unknown)}\n")
    return summary + "Written to:\n" + "\n".join(f"  {f}" for f in files)


async def export_to_csv(args: Dict[str, Any]) -> str:
    """Export the part list and totals to CSV."""
    parts, path = _prepare_export(args, ".csv")
    records = tekla.get_part_records(parts)
    files = exporters.write_csv(records, path, args.get("overwrite", False))
    return _part_list_summary(records, files)


async def export_to_xlsx(args: Dict[str, Any]) -> str:
    """Export the part list and totals to an Excel workbook."""
    parts, path = _prepare_export(args, ".xlsx")
    records = tekla.get_part_records(parts)
    exporters.write_xlsx(records, path)
    return _part_list_summary(records, [path])


async def select_elements_by_filter_name(args: Dict[str, Any]) -> str:
    """Select what a saved selection filter matches."""
    filter_name = args["filter_name"]
    found = tekla.select_by_filter_name(filter_name)
    if not found["selected"]:
        return (f"Filter '{filter_name}' matches nothing. "
                "The current selection was not changed.")
    reply = (f"Selected {found['selected']} objects with filter '{filter_name}', "
             f"{found['parts']} of them parts.")
    if found["parts"] and found["parts"] == found["all_parts"]:
        why = f": {found['problem']}" if found["problem"] else ""
        reply = (f"WARNING: filter '{filter_name}' matches every part in the model{why}. "
                 "Check with the user before changing or deleting the selection. " + reply)
    return reply


async def show_only_selected(args: Dict[str, Any]) -> str:
    """Show only the selected objects in the current view."""
    unselected = args.get("unselected", "hidden")
    count = tekla.show_only_selected(unselected)
    others = {"hidden": "hidden", "transparent": "transparent",
              "sticks": "drawn as sticks"}[unselected]
    return (f"Showing {count} selected objects; everything else is {others}. "
            "Redraw the view in Tekla to show everything again.")


async def get_all_elements_udas(args: Dict[str, Any]) -> str:
    """List the custom attributes of the selected objects."""
    selected = tekla.get_selected_objects()
    if not selected:
        return "No elements selected. Please select elements first."

    output = f"Custom attributes of {len(selected)} elements:\n\n"
    for i, obj in enumerate(selected, 1):
        name = getattr(obj, "Name", None) or type(obj).__name__
        output += f"{i}. {name} (GUID {obj.Identifier.GUID.ToString()})\n"
        attributes = tekla.get_user_defined_attributes(obj)
        if not attributes:
            output += "   no custom attributes\n"
        for key in sorted(attributes):
            output += f"   {key}: {attributes[key]}\n"
        output += "\n"
    return output


async def select_elements_assemblies_or_main_parts(args: Dict[str, Any]) -> str:
    """Select whole assemblies, or main parts, from the selection."""
    selection_type = args["selection_type"]
    assemblies, parts = tekla.select_assemblies_or_main_parts(selection_type)
    if selection_type == "main_parts":
        return f"Selected {parts} main part(s)."
    return f"Selected {parts} part(s) from {assemblies} assembly(ies)."


async def draw_elements_labels(args: Dict[str, Any]) -> str:
    """Label the selected parts in the active view."""
    count, empty = tekla.draw_labels(args["label_properties"])
    reply = f"Labelled {count} parts. Redraw the view in Tekla to remove the labels."
    if empty:
        reply += f" No part had a value for: {', '.join(empty)} (shown as '-')."
    return reply


async def cut_elements_with_zero_class_parts(args: Dict[str, Any]) -> str:
    """Cut the selected parts with class 0 parts."""
    result = tekla.cut_with_zero_class_parts(args.get("delete_cutting_parts", False))
    where = "the selection" if result["from_selection"] else "the whole model"
    reply = (f"Made {result['cuts']} cut(s) in {result['parts']} part(s). "
             f"Cutting parts were taken from {where}; {result['cutters']} overlapped.")
    if result["already"]:
        reply += f" {result['already']} cut(s) were already there and were not repeated."
    if result["failed"]:
        reply += f" Tekla refused {result['failed']} cut(s)."
    if result["deleted"]:
        reply += f" Deleted {result['deleted']} cutting part(s)."
    return reply


async def convert_cut_parts_to_real_parts(args: Dict[str, Any]) -> str:
    """Make real parts from the part cuts on the selected parts."""
    result = tekla.convert_cuts_to_parts(args.get("remove_cuts", False))
    if not (result["created"] or result["existing"] or result["failed"]):
        return "The selected parts have no part cuts. Nothing was changed."
    reply = f"Created {result['created']} part(s) from cuts."
    if result["created"]:
        reply += " They are now selected."
    if result["existing"]:
        reply += f" {result['existing']} cut(s) already had a matching part."
    if result["removed"]:
        reply += f" Removed {result['removed']} cut(s)."
    if result["failed"]:
        reply += f" Tekla refused {result['failed']} part(s)."
    return reply


async def generate_reports(args: Dict[str, Any]) -> str:
    """Run report templates and wait for Tekla to write the reports."""
    selected_only = args.get("selected_only", False)
    if selected_only and not tekla.get_selected_objects():
        return "Nothing is selected. Select objects first, or leave out selected_only."

    model_dir = tekla.get_model_info()["path"]
    templates = reports.choose_templates(args.get("templates"), model_dir)
    folder = os.path.join(model_dir, "Reports")
    os.makedirs(folder, exist_ok=True)

    written, failed = [], []
    for template in templates:
        path = os.path.join(folder, reports.report_file_name(template))
        before = reports.modified_time(path)
        if (tekla.create_report(template, path, selected_only)
                and reports.wait_for_report(path, before)):
            written.append(path)
        else:
            failed.append(template)

    reply = f"Generated {len(written)} of {len(templates)} reports:\n"
    reply += "".join(f"  {path}\n" for path in written)
    if failed:
        reply += (f"Tekla did not write: {'; '.join(failed)}. See Tekla's session "
                  "history log.\n")
    if not tekla.is_numbering_up_to_date():
        reply += ("Warning: numbering is not up to date, so position numbers show as "
                  "(?) and reports grouped by position are wrong. Use run_numbering, "
                  "then generate the reports again.\n")
    return reply


async def export_to_ifc(args: Dict[str, Any]) -> str:
    """Export to IFC with Tekla's exporter."""
    parts, path = _prepare_export(args, ".ifc")
    # Tekla also writes a log and a part report named after the file
    for extension in (".htm", ".partReport"):
        exporters.check_free(os.path.splitext(path)[0] + extension,
                             args.get("overwrite", False))

    whole_model = args.get("whole_model", False)
    has_properties = tekla.export_ifc(path, whole_model)
    what = "the whole model" if whole_model else "the selection"
    reply = f"Exported {what} ({len(parts)} parts) to IFC4:\n  {path}\n"
    if not has_properties:
        reply += ("Warning: Tekla's default IFC property file was not found, so the file "
                  "has no weights or other property sets.\n")
    return reply


async def export_to_step(args: Dict[str, Any]) -> str:
    """Export part solids to a STEP file."""
    parts, path = _prepare_export(args, ".step")
    result = exporters.write_step(tekla.get_part_solids(parts), path)
    reply = f"Exported {len(result['solids'])} of {len(parts)} parts as solids to:\n  {path}\n"
    if result["surfaces"]:
        reply += (f"{len(result['surfaces'])} parts did not close up and were written as "
                  f"surfaces: {', '.join(result['surfaces'])}\n")
    if result["skipped"]:
        reply += (f"{len(result['skipped'])} parts had no geometry and were left out: "
                  f"{', '.join(result['skipped'])}\n")
    return reply


async def place_cad_file(args: Dict[str, Any]) -> str:
    """Place a DWG or DXF in the model or in a drawing."""
    at = tuple(float(args.get(axis, 0)) for axis in "xyz")
    scale = float(args.get("scale", 1))
    replace = args.get("replace", False)
    if args["target"] == "model":
        placed = cad_placing.place_in_model(tekla, args["path"], at, scale, replace)
        left, bottom, right, top = placed["box"]
        return (f"Placed {placed['file']} in the model as a reference model"
                f"{', in place of the one before' if placed['replaced'] else ''}. It covers "
                f"about x {left:.0f} to {right:.0f} and y {bottom:.0f} to {top:.0f} mm; check "
                "that against the grid. Save the model to keep it.")
    if args["target"] != "drawing":
        raise ValueError("target must be model or drawing.")

    placed = cad_placing.place_in_drawing(
        tekla, args["path"], args.get("drawing"), args.get("view"), at, scale, replace,
        args.get("center_on_sheet", False))
    left, bottom, right, top = placed["box"]
    width, height = placed["sheet"]
    ratio = placed["view_scale"]
    reply = (f"Placed {placed['file']} in view {placed['view']} of {placed['label']} at "
             f"1:{ratio:g}{', in place of the one before' if placed['replaced'] else ''}. On the "
             f"{width:g} x {height:g} mm sheet it is {right - left:.0f} x {top - bottom:.0f} mm.")
    if left < 0 or bottom < 0 or right > width or top > height:
        if right - left > width or top - bottom > height:
            least = ratio * max((right - left) / width, (top - bottom) / height)
            reply += (f" It is too large for the sheet at this scale: it needs 1:{least:.0f} "
                      "or smaller, or a larger sheet.")
        else:
            reply += (" Part of it is off the sheet; run this again with center_on_sheet and "
                      "replace set to true.")
    return reply + " Save the model to keep it."


async def remove_cad_file(args: Dict[str, Any]) -> str:
    """Take a placed file out of the model or a drawing, once confirmed."""
    file, confirm = args.get("file"), args.get("confirm") is True
    if args["target"] == "model":
        result = cad_placing.remove_from_model(tekla, file, confirm)
        place, what = "the model", "reference model(s)"
    elif args["target"] == "drawing":
        result = cad_placing.remove_from_drawing(
            tekla, file, args.get("drawing"), args.get("view"), confirm)
        place, what = result["label"], "DWG or DXF file(s)"
    else:
        raise ValueError("target must be model or drawing.")

    def listed(lines):
        return "".join(f"\n  {line}" for line in lines)

    found, others = result["found"], result["others"]
    if not found:
        reply = f"Nothing was taken out: {place} has no {what}"
        if others:
            return f"{reply} from {file}. It has:{listed(others)}"
        return f"{reply}."
    if not confirm:
        return (f"Nothing was taken out. {place[0].upper()}{place[1:]} has {len(found)} {what}"
                f"{f' from {file}' if file else ''}:{listed(found)}\n"
                + ("Call again with confirm set to true to take out what is listed."
                   if file else "To take one out, give its name as file."))
    if result["removed"] < len(found):
        return (f"Tekla took out {result['removed']} of {len(found)} {what} in {place}:"
                f"{listed(found)}")
    reply = (f"Took out {len(found)} {what} from {place}:{listed(found)}\n"
             "The file itself is still on disk. Save the model to keep this change.")
    if args["target"] == "drawing":
        reply += (f" A copy in the {cad_placing.COPIES} folder is kept, as another drawing "
                  "may use it.")
    return reply


async def export_pdf_to_cad(args: Dict[str, Any]) -> str:
    """Convert a PDF drawing to DXF or DWG."""
    try:
        folder = tekla.get_model_info()["path"]
    except Exception:
        folder = None    # Tekla is closed: the file goes beside the PDF
    return pdf_to_cad.convert(args, folder)


async def create_bolts(args: Dict[str, Any]) -> str:
    return json.dumps(detailing.create_bolts(tekla, args), indent=1)


async def create_welds(args: Dict[str, Any]) -> str:
    return json.dumps(detailing.create_welds(tekla, args), indent=1)


async def detail_parts(args: Dict[str, Any]) -> str:
    return json.dumps(detailing.detail_parts(tekla, args), indent=1)


async def create_advanced_parts(args: Dict[str, Any]) -> str:
    return json.dumps(detailing.create_advanced_parts(tekla, args), indent=1)


async def manage_assemblies(args: Dict[str, Any]) -> str:
    return json.dumps(detailing.manage_assemblies(tekla, args), indent=1)


async def create_reinforcement(args: Dict[str, Any]) -> str:
    return json.dumps(concrete.create_reinforcement(tekla, args), indent=1)


async def list_reinforcement(args: Dict[str, Any]) -> str:
    return json.dumps(concrete.list_reinforcement(tekla, args), indent=1)


async def manage_pours(args: Dict[str, Any]) -> str:
    return json.dumps(concrete.manage_pours(tekla, args), indent=1)


async def run_clash_check(args: Dict[str, Any]) -> str:
    return json.dumps(workspace.run_clash_check(tekla, args), indent=1)


async def manage_visualization(args: Dict[str, Any]) -> str:
    return json.dumps(workspace.manage_visualization(tekla, args), indent=1)


async def manage_model_workspace(args: Dict[str, Any]) -> str:
    return json.dumps(workspace.manage_model_workspace(tekla, args), indent=1)


async def query_catalogs_and_settings(args: Dict[str, Any]) -> str:
    return json.dumps(workspace.query_catalogs_and_settings(tekla, args), indent=1)


async def manage_drawings(args: Dict[str, Any]) -> str:
    return json.dumps(drawing_ops.manage_drawings(tekla, args), indent=1)


async def annotate_drawing(args: Dict[str, Any]) -> str:
    return json.dumps(drawing_ops.annotate_drawing(tekla, args), indent=1)


async def sketch_in_drawing(args: Dict[str, Any]) -> str:
    return json.dumps(drawing_ops.sketch_in_drawing(tekla, args), indent=1)


async def export_fabrication_and_model(args: Dict[str, Any]) -> str:
    return json.dumps(fabrication_exports.export_fabrication_and_model(tekla, args), indent=1)


async def manage_phases(args: Dict[str, Any]) -> str:
    return json.dumps(project_planning.manage_phases(tekla, args), indent=1)


async def manage_tasks(args: Dict[str, Any]) -> str:
    return json.dumps(project_planning.manage_tasks(tekla, args), indent=1)


async def manage_reference_models(args: Dict[str, Any]) -> str:
    return json.dumps(collaboration.manage_reference_models(tekla, args), indent=1)


async def manage_point_clouds(args: Dict[str, Any]) -> str:
    return json.dumps(collaboration.manage_point_clouds(tekla, args), indent=1)


async def manage_model_sharing(args: Dict[str, Any]) -> str:
    return json.dumps(collaboration.manage_model_sharing(tekla, args), indent=1)


async def manage_loads(args: Dict[str, Any]) -> str:
    return json.dumps(analysis.manage_loads(tekla, args), indent=1)


async def manage_analysis_models(args: Dict[str, Any]) -> str:
    return json.dumps(analysis.manage_analysis_models(tekla, args), indent=1)


HANDLERS = {entry.name: globals()[entry.name] for entry in TOOLS}


async def list_tools() -> List[Tool]:
    return list(TOOLS)


async def handle_tool_call(name: str, arguments: Dict[str, Any]) -> str:
    handler = HANDLERS.get(name)
    return await handler(arguments) if handler else f"Unknown tool: {name}"


class ServerWithTools(MCPServer):
    """MCPServer that also offers the tools in this file."""

    # Set when serving over HTTP, where the caller is not sitting at this PC
    remote = False

    # Run before every tool, to repair the link to Tekla if it has gone stale
    before_call = None

    def __init__(self, name: str, tekla_bin: str):
        super().__init__(name)
        self.tekla_bin = tekla_bin

    async def list_tools(self):
        return await super().list_tools() + TOOLS

    async def call_tool(self, name, arguments, context=None):
        arguments = arguments or {}
        if self.remote:
            check_remote_arguments(arguments)
        if self.before_call:
            self.before_call()
        if name not in HANDLERS:
            return await super().call_tool(name, arguments, context)
        global tekla
        try:
            # Connect on first use, so the server starts even with Tekla closed
            if tekla is None:
                try:
                    tekla = TeklaModel(self.tekla_bin)
                except Exception:
                    if name not in WITHOUT_TEKLA:
                        raise
            text = await handle_tool_call(name, arguments)
        except Exception as error:
            raise ToolError(str(error)) from error
        return CallToolResult(content=[TextContent(type="text", text=text)])
