#!/usr/bin/env python3
"""Render a Claude Code conversation (.jsonl transcript) to a single static HTML file.

Usage: python3 render.py INPUT.jsonl OUTPUT.html
All CSS is embedded; images are inlined as data URIs; no JS required (uses <details>).
"""
import json, sys, html, re, os
from markdown_it import MarkdownIt

# ----------------------------------------------------------------------------- helpers

def esc(s):
    return html.escape(s if isinstance(s, str) else str(s))

# CommonMark engine: respects 2-space-per-level nested lists (the way Claude/Kevin
# write them), plus GFM tables and strikethrough. html disabled => raw HTML escaped.
_MD = MarkdownIt("commonmark").enable("table").enable("strikethrough")

def render_md(text):
    if not text:
        return ""
    return _MD.render(text)

# strip harness wrapper blocks that are noise in a shared transcript
_WRAP_RE = re.compile(
    r'<(system-reminder|ide_opened_file|ide_selection|local-command-caveat)>.*?</\1>',
    re.DOTALL)

def clean_user_text(text):
    if not text:
        return ""
    text = _WRAP_RE.sub('', text)
    return text.strip()

def fmt_ts(ts):
    if not ts:
        return ""
    # 2026-06-09T23:45:35.41...Z  -> 2026-06-09 23:45 UTC
    m = re.match(r'(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})', ts)
    return f"{m.group(1)} {m.group(2)}" if m else ts

TOOL_ICONS = {
    'Read': '📖', 'Edit': '✏️', 'Write': '📝', 'PowerShell': '▶', 'Bash': '▶',
    'Grep': '🔎', 'Glob': '🔎', 'TodoWrite': '☑', 'Workflow': '🧩', 'Agent': '🤖',
    'ToolSearch': '🔧', 'WebFetch': '🌐', 'WebSearch': '🌐',
}

def pre(text, cls="out"):
    return f'<pre class="{cls}">{esc(text)}</pre>'

def details(summary_html, body_html, cls="", open=False):
    o = " open" if open else ""
    return (f'<details class="{cls}"{o}><summary>{summary_html}</summary>'
            f'<div class="det-body">{body_html}</div></details>')

# ----------------------------------------------------------------------------- tool rendering

def short_path(p):
    if not isinstance(p, str):
        return esc(p)
    return esc(p.replace('\\', '/').split('/')[-1] if '/' in p or '\\' in p else p)

def render_tool_input(name, inp):
    """Return (summary_suffix_html, body_html)."""
    if not isinstance(inp, dict):
        return "", pre(json.dumps(inp, indent=2, ensure_ascii=False))
    suffix, parts = "", []

    def code(s):
        return pre(s, "code")

    if name in ('Read', 'Write', 'Edit', 'NotebookEdit') and 'file_path' in inp:
        suffix = f'<code class="path">{esc(inp["file_path"])}</code>'
    if name in ('PowerShell', 'Bash'):
        if inp.get('description'):
            suffix = f'<span class="desc">{esc(inp["description"])}</span>'
        if inp.get('command'):
            parts.append(code(inp['command']))
    elif name == 'Write':
        if inp.get('content'):
            parts.append(details("file contents", code(inp['content'])))
    elif name == 'Edit':
        diff = ""
        if 'old_string' in inp:
            diff += f'<div class="diff-old">{esc(inp["old_string"])}</div>'
        if 'new_string' in inp:
            diff += f'<div class="diff-new">{esc(inp["new_string"])}</div>'
        if inp.get('replace_all'):
            diff += '<div class="meta-note">replace_all: true</div>'
        if diff:
            parts.append(f'<div class="diff">{diff}</div>')
    elif name in ('Grep', 'Glob'):
        bits = []
        for k in ('pattern', 'path', 'glob', 'output_mode', 'type'):
            if inp.get(k):
                bits.append(f'<span class="kv"><b>{k}</b> <code>{esc(inp[k])}</code></span>')
        suffix = " ".join(bits)
    elif name == 'TodoWrite':
        todos = inp.get('todos', [])
        items = []
        for t in todos:
            st = t.get('status', '')
            mark = {'completed': '✓', 'in_progress': '▸', 'pending': '○'}.get(st, '•')
            items.append(f'<li class="todo todo-{esc(st)}">{mark} {esc(t.get("content", t.get("activeForm","")))}</li>')
        parts.append(f'<ul class="todos">{"".join(items)}</ul>')
    elif name == 'Workflow':
        if inp.get('name'):
            suffix = f'<code>{esc(inp["name"])}</code>'
        if inp.get('description'):
            parts.append(f'<div class="desc">{esc(inp["description"])}</div>')
        if inp.get('script'):
            parts.append(details("script", code(inp['script'])))
        if inp.get('scriptPath'):
            parts.append(f'<div class="meta-note">scriptPath: {esc(inp["scriptPath"])}</div>')
    elif name == 'Agent':
        if inp.get('description'):
            suffix = f'<span class="desc">{esc(inp["description"])}</span>'
        if inp.get('prompt'):
            parts.append(details("prompt", render_md(inp['prompt'])))
    elif name in ('ToolSearch',):
        if inp.get('query'):
            suffix = f'<code>{esc(inp["query"])}</code>'
    else:
        # generic fallback
        parts.append(pre(json.dumps(inp, indent=2, ensure_ascii=False)))
    return suffix, "".join(parts)

def render_result_body(res):
    """Return (body_html, is_error). body is the raw OUT content (no wrapper)."""
    if res is None:
        return '<span class="muted">— no result captured —</span>', False
    content = res.get('content')
    is_err = bool(res.get('is_error'))
    if isinstance(content, str):
        body = pre(content) if content.strip() else '<span class="muted">— empty —</span>'
    elif isinstance(content, list):
        chunks = []
        for b in content:
            if not isinstance(b, dict):
                chunks.append(pre(str(b)))
            elif b.get('type') == 'text':
                chunks.append(pre(b.get('text', '')))
            elif b.get('type') == 'image':
                chunks.append(render_image_block(b))
            elif b.get('type') == 'tool_reference':
                chunks.append(pre(json.dumps(b, indent=2, ensure_ascii=False)))
            else:
                chunks.append(pre(json.dumps(b, ensure_ascii=False)))
        body = "".join(chunks) or '<span class="muted">— empty —</span>'
    else:
        body = pre(str(content))
    return body, is_err

def render_image_block(b):
    src = b.get('source', {})
    if src.get('type') == 'base64':
        mt = src.get('media_type', 'image/png')
        data = src.get('data', '')
        return f'<img class="att-img" src="data:{mt};base64,{data}" loading="lazy" alt="embedded image">'
    return '<div class="meta-note">[image: unsupported source]</div>'

# ----------------------------------------------------------------------------- string classification

def classify_user_string(s):
    st = s.lstrip()
    if st.startswith('<local-command-caveat>'):
        return ('skip', None)
    if st.startswith('<command-name>'):
        name = re.search(r'<command-name>(.*?)</command-name>', s, re.DOTALL)
        args = re.search(r'<command-args>(.*?)</command-args>', s, re.DOTALL)
        cmd = (name.group(1).strip() if name else '')
        a = (args.group(1).strip() if args else '')
        label = f"{cmd} {a}".strip()
        return ('command', label)
    if st.startswith('<local-command-stdout>'):
        inner = re.search(r'<local-command-stdout>(.*?)</local-command-stdout>', s, re.DOTALL)
        txt = inner.group(1).strip() if inner else ''
        return ('skip', None) if not txt else ('stdout', txt)
    if st.startswith('<task-notification>'):
        return ('task', s)
    if st.startswith('This session is being continued'):
        return ('compact', s)
    return ('user', s)

# ----------------------------------------------------------------------------- main pass

def load_records(path):
    recs = []
    with open(path, encoding='utf-8') as fh:
        for line in fh:
            line = line.strip()
            if line:
                recs.append(json.loads(line))
    return recs

def build_result_map(recs):
    m = {}
    for d in recs:
        if d.get('type') != 'user':
            continue
        msg = d.get('message')
        if not isinstance(msg, dict):
            continue
        c = msg.get('content')
        if isinstance(c, list):
            for b in c:
                if isinstance(b, dict) and b.get('type') == 'tool_result':
                    tid = b.get('tool_use_id')
                    if tid:
                        m[tid] = b
    return m

def gather_meta(recs):
    meta = {'title': None, 'first_ts': None, 'last_ts': None, 'cwd': None,
            'branch': None, 'version': None, 'models': set(), 'user_turns': 0,
            'assistant_turns': 0, 'tools': 0}
    for d in recs:
        if d.get('type') == 'ai-title' and d.get('aiTitle'):
            meta['title'] = d['aiTitle']
        ts = d.get('timestamp')
        if ts:
            if not meta['first_ts']:
                meta['first_ts'] = ts
            meta['last_ts'] = ts
        if d.get('cwd'):
            meta['cwd'] = d['cwd']
        if d.get('gitBranch'):
            meta['branch'] = d['gitBranch']
        if d.get('version'):
            meta['version'] = d['version']
        msg = d.get('message')
        if d.get('type') == 'assistant' and isinstance(msg, dict):
            if msg.get('model'):
                meta['models'].add(msg['model'])
            for b in msg.get('content', []):
                if isinstance(b, dict) and b.get('type') == 'tool_use':
                    meta['tools'] += 1
    return meta

def render(path):
    recs = load_records(path)
    results = build_result_map(recs)
    meta = gather_meta(recs)
    out = []
    user_turns = 0

    # buffer for merging consecutive assistant records into one visual bubble
    asst_buf = {'parts': [], 'model': ''}

    def flush_asst():
        if not asst_buf['parts']:
            return
        model = asst_buf['model']
        out.append(f'<div class="msg assistant"><div class="role-tag">Claude '
                   f'<span class="model">{esc(model)}</span></div>'
                   f'<div class="bubble">{"".join(asst_buf["parts"])}</div></div>')
        asst_buf['parts'] = []
        asst_buf['model'] = ''

    for d in recs:
        t = d.get('type')

        if t == 'assistant':
            msg = d.get('message')
            if isinstance(msg, dict):
                parts = render_assistant_parts(msg, results, d)
                if parts:
                    if not asst_buf['model'] and msg.get('model'):
                        asst_buf['model'] = msg.get('model')
                    asst_buf['parts'].extend(parts)
            continue

        # any non-assistant *visible* element flushes the buffered assistant bubble.
        # invisible/skipped records (tool_results, caveats) return early below
        # without flushing, so they don't fragment a tool-call chain.

        if t == 'system' and d.get('subtype') == 'compact_boundary':
            flush_asst()
            cm = d.get('compactMetadata', {})
            pre_tok = cm.get('preTokens')
            note = f"context compaction" + (f" · {pre_tok:,} tokens summarized" if pre_tok else "")
            out.append(f'<div class="divider"><span>⎯⎯ {esc(note)} ⎯⎯</span></div>')
            continue

        if t == 'attachment':
            a = d.get('attachment', {})
            if a.get('type') == 'file':
                flush_asst()
                f = a.get('content', {}).get('file', {})
                fname = a.get('filename') or f.get('filePath') or 'file'
                body = pre(f.get('content', ''))
                out.append(f'<div class="msg attach"><div class="att-card">'
                           f'{details(f"📎 attached file <code>{esc(fname)}</code>", body)}'
                           f'</div></div>')
            continue

        if t == 'user':
            msg = d.get('message')
            if not isinstance(msg, dict):
                continue
            c = msg.get('content')

            if isinstance(c, str):
                kind, payload = classify_user_string(c)
                if kind == 'skip':
                    continue
                flush_asst()
                if kind == 'command':
                    out.append(f'<div class="msg meta-line"><span class="cmd-chip">⌘ {esc(payload)}</span></div>')
                elif kind == 'stdout':
                    out.append(f'<div class="msg meta-line">{details("command output", pre(payload))}</div>')
                elif kind == 'task':
                    summ = "⚙ background task notification"
                    out.append(f'<div class="msg meta-line">{details(summ, pre(payload))}</div>')
                elif kind == 'compact':
                    out.append(f'<div class="msg compact-summary">'
                               f'{details("📋 Context summary (carried across compaction)", render_md(payload), open=False)}'
                               f'</div>')
                else:  # user
                    user_turns += 1
                    out.append(render_user_bubble([{'type': 'text', 'text': payload}], user_turns))
                continue

            if isinstance(c, list):
                kinds = {b.get('type') for b in c if isinstance(b, dict)}
                if 'tool_result' in kinds:
                    continue  # rendered alongside its tool_use
                # human turn (text / image)
                # skip if nothing but stripped-away reminders
                has_real = False
                for b in c:
                    if isinstance(b, dict):
                        if b.get('type') == 'image':
                            has_real = True
                        elif b.get('type') == 'text' and clean_user_text(b.get('text', '')):
                            has_real = True
                if not has_real:
                    continue
                flush_asst()
                user_turns += 1
                out.append(render_user_bubble(c, user_turns))
            continue

    flush_asst()
    body = "\n".join(out)
    return PAGE.format(
        title=esc(meta['title'] or "Claude Code Conversation"),
        header=render_header(meta),
        body=body,
        css=CSS,
    )

def render_user_bubble(blocks, n):
    parts = []
    for b in blocks:
        if not isinstance(b, dict):
            continue
        if b.get('type') == 'text':
            txt = clean_user_text(b.get('text', ''))
            if txt:
                parts.append(f'<div class="md">{render_md(txt)}</div>')
        elif b.get('type') == 'image':
            parts.append(render_image_block(b))
    inner = "".join(parts)
    return (f'<div class="msg user"><div class="role-tag">Kevin</div>'
            f'<div class="bubble">{inner}</div></div>')

def render_assistant_parts(msg, results, rec):
    """Return a list of HTML part strings for one assistant record (no bubble wrapper)."""
    blocks = msg.get('content', [])
    if not isinstance(blocks, list):
        return []
    parts = []
    for b in blocks:
        if not isinstance(b, dict):
            continue
        bt = b.get('type')
        if bt == 'thinking':
            txt = b.get('thinking', '')
            if txt.strip():
                parts.append(details('Thinking', f'<div class="md think">{render_md(txt)}</div>', cls="thinking", open=True))
        elif bt == 'text':
            txt = b.get('text', '')
            if txt.strip():
                parts.append(f'<div class="md">{render_md(txt)}</div>')
        elif bt == 'tool_use':
            parts.append(render_tool_use(b, results))
    if rec.get('isApiErrorMessage'):
        parts.append(f'<div class="result err"><div class="det-body">{pre(_first_text(blocks))}</div></div>')
    return parts

def _first_text(blocks):
    for b in blocks:
        if isinstance(b, dict) and b.get('type') == 'text':
            return b.get('text', '')
    return ''

def io_row(label, body):
    return (f'<div class="io"><span class="io-label">{label}</span>'
            f'<div class="io-body">{body}</div></div>')

def render_tool_use(b, results):
    name = b.get('name', 'tool')
    inp = b.get('input', {})
    suffix, in_body = render_tool_input(name, inp)
    res = results.get(b.get('id'))
    out_body, is_err = render_result_body(res)
    state = 'err' if is_err else ('pending' if res is None else 'ok')
    head = (f'<div class="tool-head"><span class="dot"></span>'
            f'<span class="tool-name">{esc(name)}</span>'
            f'{(" " + suffix) if suffix else ""}</div>')
    rows = ""
    if in_body.strip():
        rows += io_row("IN", in_body)
    rows += io_row("OUT", out_body)
    return f'<div class="tool tool-{state}">{head}{rows}</div>'

def render_header(meta):
    models = ", ".join(sorted(meta['models'])) or "—"
    rows = [
        ("Model", esc(models)),
        ("Started", esc(fmt_ts(meta['first_ts']))),
        ("Ended", esc(fmt_ts(meta['last_ts']))),
        ("Working dir", esc(meta['cwd'] or '—')),
        ("Git branch", esc(meta['branch'] or '—')),
        ("Tool calls", str(meta['tools'])),
    ]
    cells = "".join(f'<div class="hk">{k}</div><div class="hv">{v}</div>' for k, v in rows)
    return (f'<h1>{esc(meta["title"] or "Claude Code Conversation")}</h1>'
            f'<div class="hgrid">{cells}</div>')

# ----------------------------------------------------------------------------- template + css

CSS = r"""
/* palette modeled on the VS Code "Dark Modern" theme used by the extension */
:root{
  --bg:#1e1e1e; --panel:#252526; --panel2:#2d2d2e; --border:#3a3a3a;
  --fg:#cccccc; --fg-bright:#e6e6e6; --fg-dim:#9d9d9d; --muted:#808080;
  --accent:#4daafc; --green:#89d185; --red:#f14c4c;
  --code:#181818; --rail:#454545;
  --diff-old-bg:#3c1c1e; --diff-old-fg:#e6a9a9;
  --diff-new-bg:#16361f; --diff-new-fg:#a9dcb6;
}
*{box-sizing:border-box}
html{scroll-behavior:smooth}
body{margin:0;background:var(--bg);color:var(--fg);
  font:14px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;}
.wrap{max-width:900px;margin:0 auto;padding:28px 20px 120px;}
header{border:1px solid var(--border);background:var(--panel);border-radius:8px;
  padding:18px 22px;margin-bottom:26px;}
header h1{margin:0 0 14px;font-size:21px;line-height:1.3;color:var(--fg-bright);}
.hgrid{display:grid;grid-template-columns:auto 1fr;gap:4px 16px;font-size:12.5px;}
.hk{color:var(--muted);}
.hv{color:var(--fg);word-break:break-all;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;}
.msg{margin:16px 0;display:flex;flex-direction:column;}
.role-tag{font-size:11px;font-weight:600;letter-spacing:.06em;text-transform:uppercase;
  color:var(--muted);margin-bottom:6px;}
.model{font-weight:400;text-transform:none;letter-spacing:0;color:var(--accent);
  font-family:ui-monospace,monospace;font-size:10.5px;margin-left:6px;}
.bubble{padding:0;}
.msg.user .role-tag{color:var(--accent);}
.msg.user .bubble{background:var(--panel);border:1px solid var(--border);
  border-radius:6px;padding:2px 16px;}
.msg.assistant .bubble{background:transparent;}
.md{overflow-wrap:anywhere;}
.md p{margin:11px 0;}
.md h1,.md h2,.md h3,.md h4{line-height:1.3;margin:18px 0 8px;color:var(--fg-bright);}
.md h1{font-size:1.45em;border-bottom:1px solid var(--border);padding-bottom:.2em;}
.md h2{font-size:1.28em;border-bottom:1px solid var(--border);padding-bottom:.2em;}
.md h3{font-size:1.12em;} .md h4{font-size:1em;}
.md code{background:var(--code);padding:.12em .4em;border-radius:4px;font-size:.86em;
  font-family:ui-monospace,SFMono-Regular,Menlo,monospace;color:#d7ba7d;}
.md pre{background:var(--code);border:1px solid var(--border);border-radius:5px;
  padding:11px 13px;overflow:auto;}
.md pre code{background:none;padding:0;font-size:.85em;color:var(--fg);}
.md ul,.md ol{padding-left:1.5em;margin:9px 0;}
.md li{margin:3px 0;}
.md li>ul,.md li>ol{margin:3px 0;}
.md blockquote{border-left:3px solid var(--rail);margin:10px 0;padding:2px 14px;color:var(--fg-dim);}
.md table{border-collapse:collapse;margin:12px 0;font-size:.92em;}
.md th,.md td{border:1px solid var(--border);padding:6px 10px;}
.md th{background:var(--panel2);}
.md a{color:var(--accent);text-decoration:none;} .md a:hover{text-decoration:underline;}
.md img{max-width:100%;border-radius:6px;}
img.att-img{max-width:100%;border:1px solid var(--border);border-radius:6px;margin:10px 0;display:block;}
/* details / collapsibles */
details{margin:7px 0;border:1px solid var(--border);border-radius:5px;background:var(--panel);overflow:hidden;}
details>summary{cursor:pointer;padding:6px 11px;font-size:12.5px;color:var(--fg-dim);
  list-style:none;user-select:none;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;}
details>summary::-webkit-details-marker{display:none;}
details>summary::before{content:"\25B8  ";color:var(--muted);}
details[open]>summary::before{content:"\25BE  ";}
details>summary:hover{color:var(--fg);}
.det-body{padding:8px 11px 10px;border-top:1px solid var(--border);}
/* thinking */
details.thinking{background:#232323;border-color:var(--border);border-left:3px solid var(--rail);}
details.thinking>summary{color:var(--fg-dim);}
.think{font-size:.95em;color:#b0b0b0;}
.think p{margin:9px 0;}
/* tool card */
.tool{background:var(--panel);border:1px solid var(--border);border-left:3px solid var(--muted);
  border-radius:6px;margin:9px 0;padding:9px 12px;}
.tool-ok{border-left-color:var(--green);}
.tool-err{border-left-color:var(--red);}
.tool-pending{border-left-color:var(--muted);}
.tool-head{display:flex;flex-wrap:wrap;align-items:center;gap:8px;font-size:13px;}
.dot{width:8px;height:8px;border-radius:50%;background:var(--muted);flex:0 0 auto;}
.tool-ok .dot{background:var(--green);} .tool-err .dot{background:var(--red);}
.tool-name{font-weight:600;color:var(--fg-bright);font-family:ui-monospace,SFMono-Regular,Menlo,monospace;}
.tool .desc{color:var(--muted);font-weight:400;}
code.path{background:var(--code);padding:.1em .45em;border-radius:4px;color:#9cdcaa;
  font-family:ui-monospace,monospace;font-size:.85em;word-break:break-all;}
.kv b{color:var(--muted);font-weight:600;margin-right:3px;}
.kv code,.tool-head code{background:var(--code);padding:.1em .4em;border-radius:4px;font-size:.85em;
  color:var(--fg);font-family:ui-monospace,monospace;}
.kv{margin-right:6px;}
/* IN / OUT rows */
.io{display:flex;gap:10px;margin:7px 0 2px;align-items:flex-start;}
.io-label{flex:0 0 28px;text-align:right;padding-top:8px;font:600 10px/1 ui-monospace,monospace;
  letter-spacing:.08em;color:var(--muted);text-transform:uppercase;}
.io-body{flex:1 1 auto;min-width:0;}
pre.out,pre.code{background:var(--code);border:1px solid var(--border);border-radius:5px;
  padding:9px 11px;margin:0;overflow:auto;max-height:340px;font-size:12.5px;line-height:1.5;
  font-family:ui-monospace,SFMono-Regular,Menlo,monospace;white-space:pre-wrap;overflow-wrap:anywhere;color:var(--fg);}
.io .muted{font-size:12.5px;}
.muted{color:var(--muted);font-style:italic;}
/* diff */
.diff{margin:0;}
.diff-old,.diff-new{white-space:pre-wrap;overflow-wrap:anywhere;padding:7px 11px;border-radius:4px;
  font-family:ui-monospace,monospace;font-size:12.5px;line-height:1.5;margin:3px 0;max-height:300px;overflow:auto;}
.diff-old{background:var(--diff-old-bg);color:var(--diff-old-fg);}
.diff-new{background:var(--diff-new-bg);color:var(--diff-new-fg);}
.meta-note{color:var(--muted);font-size:12px;font-style:italic;margin:4px 0;}
/* todos */
ul.todos{list-style:none;padding-left:0;margin:6px 0;}
li.todo{padding:2px 0;font-size:13px;}
li.todo-completed{color:var(--green);} li.todo-in_progress{color:var(--accent);font-weight:600;}
li.todo-pending{color:var(--muted);}
/* meta lines */
.meta-line{margin:9px 0;}
.cmd-chip{display:inline-block;background:var(--panel);border:1px solid var(--border);
  border-radius:4px;padding:3px 12px;font-size:12.5px;font-family:ui-monospace,monospace;color:var(--accent);}
.compact-summary details{background:#1d2733;border-color:#33455c;}
.compact-summary>details>summary{color:var(--accent);}
/* divider */
.divider{display:flex;justify-content:center;margin:30px 0;}
.divider span{color:var(--muted);font-size:12px;letter-spacing:.05em;
  font-family:ui-monospace,monospace;}
.attach .att-card{width:100%;}
footer{text-align:center;color:var(--muted);font-size:12px;margin-top:50px;}
"""

PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>{css}</style>
</head>
<body>
<div class="wrap">
<header>{header}</header>
{body}
<footer>Rendered from a Claude Code transcript · static HTML, no tracking</footer>
</div>
</body>
</html>
"""

# ----------------------------------------------------------------------------- index page

INDEX_CSS = CSS + r"""
/* index landing: fixed left sidebar + main column */
body.index .layout{display:flex;min-height:100vh;}
.sidebar{flex:0 0 290px;border-right:1px solid var(--border);background:var(--panel);
  padding:22px 16px;position:sticky;top:0;align-self:flex-start;height:100vh;overflow:auto;}
.sidebar .brand{font-size:15px;font-weight:600;color:var(--fg-bright);margin:0 6px 4px;}
.sidebar .brand-sub{font-size:11.5px;color:var(--muted);margin:0 6px 18px;line-height:1.4;}
.tx-list{list-style:none;margin:0;padding:0;}
.tx-list li{margin:0 0 8px;}
.tx-link{display:block;text-decoration:none;border:1px solid var(--border);border-radius:6px;
  padding:10px 12px;background:var(--bg);color:var(--fg);transition:border-color .12s,background .12s;}
.tx-link:hover{border-color:var(--accent);background:var(--panel2);}
.tx-link .tx-title{display:block;color:var(--fg-bright);font-weight:600;font-size:13px;line-height:1.35;}
.tx-link .tx-meta{display:block;color:var(--muted);font-size:11px;margin-top:5px;
  font-family:ui-monospace,SFMono-Regular,Menlo,monospace;}
.main{flex:1 1 auto;min-width:0;padding:48px 40px;max-width:760px;}
.main h1{margin:0 0 10px;font-size:24px;color:var(--fg-bright);}
.main p{color:var(--fg-dim);max-width:60ch;}
.count-chip{display:inline-block;margin-top:6px;font-size:11px;color:var(--muted);
  font-family:ui-monospace,monospace;letter-spacing:.04em;}
"""

INDEX_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Claude Code Transcripts</title>
<style>{css}</style>
</head>
<body class="index">
<div class="layout">
<nav class="sidebar">
<div class="brand">Claude Code Transcripts</div>
<div class="brand-sub">Shared sessions, rendered to static HTML.</div>
<ul class="tx-list">{items}</ul>
</nav>
<main class="main">
<h1>Transcripts</h1>
<p>A small archive of Claude Code sessions, rendered to standalone HTML pages.
Pick a session from the list on the left to read the full transcript.</p>
<span class="count-chip">{count} transcript{plural} indexed</span>
</main>
</div>
</body>
</html>
"""

def load_manifest(docs_dir):
    path = os.path.join(docs_dir, 'transcripts.json')
    with open(path, encoding='utf-8') as fh:
        return json.load(fh)

def render_index_item(entry):
    meta_bits = [b for b in (
        entry.get('model'),
        entry.get('started'),
        (f"{entry['tools']} tool calls" if entry.get('tools') is not None else None),
    ) if b]
    meta = esc(" · ".join(meta_bits))
    return (f'<li><a class="tx-link" href="{esc(entry["file"])}">'
            f'<span class="tx-title">{esc(entry.get("title") or entry["file"])}</span>'
            f'<span class="tx-meta">{meta}</span></a></li>')

def build_index(docs_dir):
    entries = load_manifest(docs_dir)
    items = "".join(render_index_item(e) for e in entries)
    n = len(entries)
    return INDEX_PAGE.format(css=INDEX_CSS, items=items, count=n,
                             plural=("" if n == 1 else "s"))

if __name__ == '__main__':
    if len(sys.argv) == 2 and sys.argv[1] == '--index':
        docs_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'docs')
        html_out = build_index(docs_dir)
        out_path = os.path.join(docs_dir, 'index.html')
        with open(out_path, 'w', encoding='utf-8') as f:
            f.write(html_out)
        print(f"wrote {out_path} ({len(html_out):,} bytes)")
        sys.exit(0)
    if len(sys.argv) != 3:
        print("usage: render.py INPUT.jsonl OUTPUT.html", file=sys.stderr)
        print("       render.py --index   (rebuild docs/index.html from docs/transcripts.json)",
              file=sys.stderr)
        sys.exit(1)
    html_out = render(sys.argv[1])
    with open(sys.argv[2], 'w', encoding='utf-8') as f:
        f.write(html_out)
    print(f"wrote {sys.argv[2]} ({len(html_out):,} bytes)")
