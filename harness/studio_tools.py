"""The Studio's agent tools, as plain data: their names, descriptions and parameters.

Kept apart from studio.py (and importing nothing) so the MCP server the app starts for Claude Code, Codex and Neon
sessions (servers/agents.py, a script of its own) can list them without loading the app."""

TOOLS = [
    {"name": "studio_get_state",
     "description": ("Read a poster, PDF or presentation that is open (or can be opened) in the Studio editor: its revision number (rev), page sizes, the "
                     "elements of one page (id, type, x, y, w, h in points from the top left, text, style), the animations, what the user has selected on "
                     "the canvas, and human_edits_since_last_ai_read: exactly what the user changed by hand since you last read or edited it. Always call "
                     "this before editing, and again after a conflict."),
     "inputSchema": {"type": "object", "properties": {
         "path": {"type": "string", "description": "The .pdf or .pptx file (absolute path)"},
         "page": {"type": "string", "description": "Page or slide id or number; \"all\" for every page. Default: the page the user is looking at"},
         "ids": {"type": "array", "items": {"type": "string"}, "description": "Only these elements, in full detail (rich text runs, path data)"},
         "detail": {"type": "string", "description": "\"full\" for every field of every element"}},
         "required": ["path"]}},
    {"name": "studio_apply_ops",
     "description": ("Edit an open poster, PDF or presentation IN PLACE in the Studio as one atomic step; the user's open canvas updates at once and they can undo it. "
                     "Always edit the open file in place instead of spinning off a duplicate or v2 file unless the user explicitly asks for a new file. "
                     "base_rev must be the rev you read. If the user changed any element your operations touch since then, nothing is applied and you get "
                     "their edits back (conflict): read the state again and build on it. Operations (each {\"op\": ...}): "
                     "move {id|ids, dx, dy | x, y}; resize {id, w, h, anchor?, scale?}; rotate {id, rot|by}; "
                     "update_style {ids, style:{fill, stroke, sw, radius, op, font, size, color, b, i, u, align, valign, lh, ls, pad, shadow, dash, list}}; "
                     "set_text {id, text | paras:[{r:[{t, b, i, color, size}], align, list}]}; "
                     "add_element {page, el:{t: text|shape|image|table, shape?: rect|ellipse|line|arrow|triangle|diamond|star|pill|callout, x, y, w, h, text, fill, …, path (image file)}, id?}; "
                     "delete_element {ids}; duplicate {ids, dx, dy}; reorder {id, to: front|back|forward|backward}; group/ungroup {ids}; lock/unlock/hide/show {ids}; "
                     "align {ids, how: left|center|right|top|middle|bottom, to?: page|<id>}; distribute {ids, axis: h|v, gap?}; "
                     "add_animation {ids, fx: fade|fly|wipe|zoom|float|appear|pulse|grow|spin, cls: in|out|emph, on: click|with|after, dur, delay, dir, stagger?}; "
                     "set_animation {id, anims:[…]} or {page, anims:[full ordered list]}; clear_animations {ids|page}; "
                     "add_slide {after?, copy_of?, title?}; delete_slide {page}; move_slide {page, to}; set_page {page, preset|w,h, bg}; "
                     "export_pdf {to?}; export_pptx {to?}; export_png {page, to?}; save."),
     "inputSchema": {"type": "object", "properties": {
         "path": {"type": "string", "description": "The .pdf or .pptx file (absolute path)"},
         "base_rev": {"type": "integer", "description": "The rev from your last studio_get_state or studio_apply_ops answer"},
         "ops": {"type": "array", "items": {"type": "object"}, "description": "The operations, applied in order, all or nothing"},
         "summary": {"type": "string", "description": "One short line for the changelog (what you did and why)"}},
         "required": ["path", "base_rev", "ops"]}},
    {"name": "studio_new",
     "description": ("Create a brand-new poster (a print-ready .pdf) or presentation (.pptx) in a folder and open it in the Studio. "
                     "Only use this when the user asks to start a new file; to change an existing or open poster/deck, edit it in place with studio_get_state and studio_apply_ops instead of making a v2 copy. "
                     "kind: poster | presentation. preset: a0-landscape, a0-portrait, a1-landscape, a1-portrait, a3-landscape, a4-portrait, 16:9, 4:3, instagram-square, instagram-story… "
                     "template: blank | academic (a scientific poster) | talk (title and content slide). Answers with the path and the state."),
     "inputSchema": {"type": "object", "properties": {
         "folder": {"type": "string"}, "name": {"type": "string"}, "kind": {"type": "string"}, "preset": {"type": "string"},
         "template": {"type": "string"}, "title": {"type": "string"}}, "required": ["folder", "name"]}},
]
