# AGENTS.md

## Repository Overview & Conventions

`tekla-mcp` is an MCP server (stdio and `--http` modes) for Tekla Structures 2026 on Windows.

- **Run tests:** `uv run pytest -v`
  - Unit tests use mocks (`tests/model_fakes.py`).
  - `tests/test_tekla_api.py` reflects against the installed Tekla Structures 2026.0 `.NET` assemblies (`TEKLA_BIN`, default `C:\Program Files\Tekla Structures\2026.0\bin`) and checks names, enums, constructors, and object setup without connecting to a model.
- **Check exact Tekla API semantics:** `tests/test_tekla_api.py` only catches missing attribute/enum names—not parameter order or silent defaults. Always verify constructor signatures, overloads, and enum semantics against the XML docs in `C:\Program Files\Tekla Structures\2026.0\bin\Tekla.Structures.*.xml` (or live .NET reflection via `clr.GetClrType(...)`).
- **Shared model helpers:** Use `model_objects.py` (`find`, `find_all`, `all_or_nothing`, `insert`, `check_body`, `catalog_names`, `numbers`, `net_list`) for GUID type checks, model-coordinate context, rollback-on-failure, and .NET typed lists.
- **HTTP remote safety:** `remote.py` blocks local file arguments (`path`, `members_file`, `marks_file`, `output_file`) and path separators inside `SETTING_NAMES` (`attributes`, `attributes_file`, `filter_name`, `nc_settings`, `symbol_file`). Any new tool parameter that accepts a saved setting name or file name must be covered in `remote.py` and `tests/test_remote.py`.
- **Verify outputs:** Tekla frequently returns `True` when it creates empty/invalid geometry or ignores unset flags. Always validate resulting bodies (`GetSolid().IsValid()`), rebar counts, bolt hits, and written output files.

---

## Code Audit Log (commit `780411f`)

### High Severity

1. **Wrong Tekla API constructor for 3-point drawing arcs** — **Fixed**
   - Files: `drawing_ops.py`, `tests/test_drawing_ops.py`, `tests/test_tekla_api.py`
   - Cause: `Tekla.Structures.Drawing.Arc(ViewBase, Point StartPoint, Point EndPoint, Point CenterPoint, ArcAttributes)` takes `CenterPoint` as the 3rd point, not `point_on_arc`.
   - First fix: Build `tsg.Arc(start, end, point_on_arc)` first and pass it to `tsd.Arc(view, geom_arc, attrs)`. **Replaced, see item 21:** printed from Tekla, five of six such arcs were wrong.

2. **Remote path-sanitization gap for `annotate_drawing.symbol_file`** — **Fixed**
   - Files: `remote.py`, `tests/test_remote.py`
   - Cause: `symbol_file` was omitted from `remote.SETTING_NAMES`, allowing remote HTTP callers to pass paths or UNC shares to `tsd.SymbolInfo(symbol_file, index)`.
   - Fix: Added `"symbol_file"` to `remote.SETTING_NAMES`.

3. **`RebarMesh` hardcoded `SPACING_TYPE_SAME_DISTANCE`** — **Fixed**
   - Files: `concrete.py`, `tests/test_concrete.py`
   - Cause: Per `Tekla.Structures.Model.xml`, `LongitudinalSpacingMethod` governs both longitudinal and cross spacings. Multi-spacing meshes (e.g. `"100 2*200"`) silently used `SPACING_TYPE_SAME_DISTANCE`.
   - Fix: Set `SPACING_TYPE_MULTIPLE_VARYING_DISTANCES` when `len(long_dists) > 1 or len(cross_dists) > 1`.

4. **`create_bolts` `_missed` tested `2 × CutLength` instead of `CutLength`** — **Fixed**
   - Files: `detailing.py`, `tests/test_detailing.py`
   - Cause: `_missed` intersected `[spot - reach, spot + reach]` with `reach = CutLength` instead of `CutLength / 2`.
   - Fix: Use `reach = abs(float(bolts.CutLength) or 100.0) / 2.0`.

5. **`create_welds` set `LengthAbove`/`PitchAbove` without switching `IntermittentType`** — **Fixed**
   - Files: `detailing.py`, `tools.py`, `tests/test_detailing.py`, `tests/test_tekla_api.py`
   - Cause: Default `BaseWeld.IntermittentType` is `CONTINUOUS`, so Tekla ignores `LengthAbove`/`PitchAbove` unless changed.
   - Fix: Added `INTERMITTENT_TYPES` and optional `intermittent_type` parameter; defaults to `CHAIN_INTERMITTENT` when `pitch_above` is set (narrowed in item 18).

### Medium Severity

6. **`sketch_in_drawing` crashed if optional `end` or `point_on_arc` was explicitly `None`** — **Fixed**
   - Files: `drawing_ops.py`, `tests/test_drawing_ops.py`
   - Cause: Used `"end" in shape` / `"point_on_arc" in shape` after `_is_complete` checked `is not None`.
   - Fix: Changed both checks to `shape.get(...) is not None`.

7. **`list_reinforcement` mishandled `RebarSet` and omitted `RebarMesh` sizes** — **Fixed**
   - Files: `concrete.py`, `tests/test_concrete.py`
   - Cause: Selected `RebarSet`s hit `hasattr(obj, "GetReinforcements")` and expanded into child bars; selected objects were not deduplicated; `RebarSet` lacked `GetNumberOfRebars()`; `RebarMesh` uses `LongitudinalSize`/`CrossSize` instead of `Size`.
   - Fix: Check `_rebar_kind_name` before expanding `GetReinforcements()`, deduplicate by GUID, sum `RebarSet` child bar counts, and format `RebarMesh` size as `f"{LongitudinalSize}/{CrossSize}"`.

8. **`pdf_to_cad.convert` turned `scale=0` into `scale=1`** — **Fixed**
   - Files: `pdf_to_cad.py`, `tests/test_pdf_to_cad.py`
   - Cause: `args.get("scale") or 1` treated `0`/`0.0` as falsy and bypassed `read()`'s `scale > 0` check.
   - Fix: Default to `1.0` only when `args.get("scale") is None`.

9. **Type and null-safety bugs in `workspace.py`** — **Fixed**
   - Files: `workspace.py`, `tests/test_workspace.py`
   - Fixes: Validate `_color` RGB/alpha are in `[0.0, 1.0]`; branch `create_base_point` fields by property type (reject `bool`, parse numeric strings via `float()`); handle `ModelHistory.GetLocalChanges()` returning `None`.

10. **`manage_point_clouds` schema advertised URLs unsupported by implementation** — **Fixed**
    - Files: `tools.py`
    - Fix: Updated schema description from `"Full path or URL of the point cloud"` to `"Full local path of the point cloud file"`. (Implementing `.Url` support remains optional future work.)

11. **`ServerWithTools.call_tool` did not normalize `arguments is None`** — **Fixed**
    - Files: `tools.py`, `tests/test_tools.py`
    - Fix: Normalize `arguments = arguments or {}` before `check_remote_arguments` and `handle_tool_call`.

12. **Minor guards missing in `drawing_ops.py`** — **Fixed**
    - Files: `drawing_ops.py`, `tests/test_drawing_ops.py`
    - Fixes: Guard `part.GetAssembly() is None` in `create_cast_unit`; validate `up_direction` is a non-zero 2D+ numeric vector in `add_straight_dimension`.

### Low Severity / Items Verified on Live Tekla

13. **`concrete.py` input & solid null-guards** — **Fixed**
    - Files: `concrete.py`, `tests/test_concrete.py`
    - Fixes: Validate `_face` and `_rebar_mesh` polygon points via `model_objects.numbers()`; guard `None` solids/points in `_inside()`.

14. **`printing.py` 0-page PDF guard & page cleanup** — **Fixed**
    - Files: `printing.py`
    - Fix: Check `len(document) == 0` in `placed()` and close `page` in `finally`.

15. **`tests/test_tekla_api.py` module coverage** — **Fixed**
    - Files: `tests/test_tekla_api.py`
    - Fix: Added `cad_placing` and `curved_beams` to `MODULES`, added `WeldIntermittentTypeEnum`, and added the 3-point `TSG.Arc` / `TSD.Arc` constructor check.

16. **`workspace.py` `GetAdvancedOption` string overload** — **Verified on live Tekla (2026-12-30), no change needed**
    - Read-only, 895 `XS_` names from Tekla's settings files through all four overloads. The string overload gives `TRUE`/`FALSE` for yes/no options (`XS_ENABLE_POUR_MANAGEMENT` is `FALSE`) and digits for numbers. No option had a value in another overload while the string was empty.
    - Do not add a fallback. The typed overloads say `True` with a default for options of another type, and for names that do not exist.

17. **`printing.py` `/CropBox` in Tekla-printed PDFs** — **Verified on Tekla's own PDFs (2026-12-30), no change needed**
    - The 8 PDFs Tekla printed for the models `Drawing 1` and `Practice` (A3, A1 and larger, written with PDFsharp) have no `/CropBox`, so moving `/MediaBox` is enough.

### Second review (2026-12-30)

18. **Fixes 3, 4 and 5 tried in the model `Practice`** — **Verified live, two of them corrected**
    - Fix 4 (bolts) is right. With a cut length of 100, Tekla finds a plate up to 50 mm from the bolt plane. If a plate starts inside that and ends outside, Tekla measures only to its near face, so refusing it is right. The message now suggests a larger `cut_length`.
    - Fix 3 (mesh) was half right: with varying distances Tekla lays each distance once, both ways, so the direction with one distance got 2 bars instead of 10. That distance is now repeated to fill the mesh; Tekla drops what falls past the edge. Distances of 0 or less are refused.
    - Fix 5 (welds): Tekla keeps length and pitch whatever the type, and the weld's solid and reported length stay the same. A length alone no longer makes a weld intermittent; a pitch does.

19. **`create_base_point.angle_to_north` is in radians** — **Fixed**
    - Files: `workspace.py`, `tools.py`, `tests/test_workspace.py`
    - Cause: `BasePoint.AngleToNorth` is in radians per the XML docs. Nothing said so, and a test passed 45.
    - Fix: The schema names the unit, and more than one turn (6.28) is refused.

20. **`select_elements_by_filter_name` selected the whole model without a word** — **Fixed**
    - Files: `operations.py`, `tools.py`, `tests/test_view_tools.py`, `tests/test_tekla_api.py`
    - Cause: An empty filter matches everything, and a badly written one can too. Tekla reports no error.
    - Fix: The reply counts the parts and starts with `WARNING` when they are every part in the model. It says why if the file has no conditions or `Tekla.Structures.Filtering.Filter` cannot read it. That library also refuses 15 of the 102 filters installed here, so it is only used to explain a match of everything.
    - Tekla also returns every assembly and control point for a part filter that matches no parts (`beam_filter` in `Drawing 1`: 3176 objects, 0 parts). The count of parts now shows this.

21. **`sketch_in_drawing` arcs came out on the wrong side or the wrong length** — **Fixed**
    - Files: `drawing_ops.py`, `tools.py`, `tests/test_drawing_ops.py`, `tests/test_tekla_api.py`
    - Cause: Tekla stores only start, end and a signed radius, so an arc made from a `Geometry3d.Arc` loses its side.
    - Fix: `_arc_for_tekla` works out the ends and the sign. The arc is on the left going from start to end; a positive radius is the short arc, a negative one the long arc.
    - Do not trust `Drawing.Arc.GetGeometricalArc()`: it swaps short and long. The rule was read from a printed PDF with short, half and long arcs on both sides.

22. **`list_reinforcement` listed a rebar set and its bars** — **Fixed**
    - Files: `concrete.py`, `tests/test_concrete.py`
    - Cause: Tekla lists the bars of a set as single bars as well, so a set of 11 bars counted twice.
    - Fix: The bars are left out, and the set shows their count and total weight (it has none of its own).
