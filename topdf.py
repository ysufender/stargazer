"""chronicler_to_pdf.py: render a Chronicler vault into one hyperlinked PDF.

Setup:  pip install markdown weasyprint pillow
Usage:  python chronicler_to_pdf.py /path/to/Stargazer -o Stargazer.pdf
"""
import re, os, html, datetime
from pathlib import Path
import markdown
from markdown.extensions.footnotes import FootnoteExtension
from PIL import Image
from weasyprint import HTML

import argparse, tempfile, sys
ap = argparse.ArgumentParser(description='Render a Chronicler vault into a single hyperlinked PDF.')
ap.add_argument('vault', help='path to the vault folder (contains Main Page.md)')
ap.add_argument('-o', '--output', help='output PDF path (default: <vault name>.pdf)')
ap.add_argument('--main', default='Main Page', help='name of the index note that defines page order')
args = ap.parse_args()
V = Path(args.vault).resolve()
OUT = Path(tempfile.mkdtemp(prefix='chronicler_pdf_'))
(OUT/'img').mkdir()
PDF_PATH = Path(args.output) if args.output else Path.cwd()/f'{V.name}.pdf'

# ---------- images ----------
imgmap = {}
IMG_EXT = {'.jpg','.jpeg','.png','.webp','.gif','.bmp'}
for p in [q for q in V.rglob('*') if q.suffix.lower() in IMG_EXT and '.git' not in q.parts]:
    im = Image.open(p)
    if im.mode in ('RGBA','LA','P'):
        im = im.convert('RGBA'); bg = Image.new('RGB', im.size, (255,255,255)); bg.paste(im, mask=im.split()[3]); im = bg
    else:
        im = im.convert('RGB')
    im.thumbnail((1400,1400))
    dst = OUT/'img'/(p.stem+'.jpg'); im.save(dst, quality=85)
    imgmap[p.name] = dst

# ---------- helpers ----------
def slugify(s):
    s = re.sub(r'<[^>]+>', '', s)
    s = html.unescape(s).lower().replace("'", '').replace('’','')
    return re.sub(r'[^a-z0-9]+', '-', s).strip('-') or 'section'

def parse(path):
    t = path.read_text(encoding='utf-8')
    meta = {}
    m = re.match(r'^---\s*\n(.*?)\n---\s*\n?', t, re.S)
    if m:
        for line in m.group(1).splitlines():
            if ':' in line:
                k, v = line.split(':', 1); meta[k.strip()] = v.strip()
        t = t[m.end():]
    return meta, t

HEAD = re.compile(r'^(#{1,6})\s+(.*?)\s*#*\s*$')
def heading_levels(text):
    fence = False; out = []
    for l in text.splitlines():
        if l.strip().startswith('```'): fence = not fence
        if not fence:
            m = HEAD.match(l)
            if m: out.append(len(m.group(1)))
    return out

def shift_headings(text, delta):
    if delta == 0: return text
    fence = False; out = []
    for l in text.splitlines():
        if l.strip().startswith('```'): fence = not fence
        m = None if fence else HEAD.match(l)
        if m:
            lvl = min(6, max(1, len(m.group(1)) + delta))
            l = '#'*lvl + ' ' + m.group(2)
        out.append(l)
    return '\n'.join(out)

INSERT = re.compile(r'^\{\{\s*insert:\s*([\w\-]+)\s*\|\s*title\s*=\s*"([^"]*)"[^}]*\}\}\s*$')

# index of insertable files
inserts = {p.stem: p for p in V.rglob('*.md') if not {'_system', '.git'} & set(p.relative_to(V).parts)}

fn_ext = FootnoteExtension(UNIQUE_IDS=True, BACKLINK_TEXT='↩')
md = markdown.Markdown(extensions=[fn_ext, 'tables', 'fenced_code', 'sane_lists'])

def convert_chunk(text):
    # images + wikilinks -> placeholders resolved later
    def img(m):
        name = m.group(1).split('|')[0].strip()
        if name in imgmap:
            return f'\n\n<figure><img src="{imgmap[name].as_uri()}" alt="{html.escape(name)}"></figure>\n\n'
        return f'*[missing image: {name}]*'
    text = re.sub(r'!\[\[([^\]]+)\]\]', img, text)
    def wl(m):
        target, _, alias = m.group(1).partition('|')
        label = alias.strip() or target.strip()
        return f'<a class="wikilink" data-target="{html.escape(target.strip(), quote=True)}">{html.escape(label)}</a>'
    text = re.sub(r'\[\[([^\]]+)\]\]', wl, text)
    h = md.convert(text); md.reset()
    return h

def assign_heading_ids(h, used, pageheads):
    def rep(m):
        lvl, inner = m.group(1), m.group(2)
        s = slugify(inner); i = s; n = 2
        while i in used: i = f'{s}-{n}'; n += 1
        used.add(i); pageheads.setdefault(s, i)
        return f'<h{lvl} id="{i}">{inner}</h{lvl}>'
    return re.sub(r'<h([1-6])>(.*?)</h\1>', rep, h, flags=re.S)

# ---------- build pages ----------
# pages = every note that is not only an insert target; order follows the main page's links
_all = [p for p in V.rglob('*.md') if not {'_system', '.git'} & set(p.relative_to(V).parts)]
_inserted = set()
for p in _all:
    _inserted |= set(re.findall(r'\{\{\s*insert:\s*([\w\-]+)', p.read_text(encoding='utf-8')))
_pages = {p.stem: p for p in _all if p.stem not in _inserted}
if args.main not in _pages: sys.exit(f'No "{args.main}.md" found in {V}')
order = [args.main]
for t in re.findall(r'\[\[([^\]|#]+)', _pages[args.main].read_text(encoding='utf-8')):
    t = t.strip()
    if t in _pages and t not in order: order.append(t)
APPENDIX = [k for k in sorted(_pages) if k not in order]
order += APPENDIX
files = _pages

used_ids = set(); pages = {}; pageheads = {}
def build_body(text, title_seen_level=1):
    """expand inserts, shift headings, return html"""
    lines = text.splitlines()
    # split into chunks
    chunks = []; cur = []
    for l in lines:
        m = INSERT.match(l.strip())
        if m:
            chunks.append(('text', '\n'.join(cur))); cur = []
            chunks.append(('insert', (m.group(1), m.group(2))))
        else: cur.append(l)
    chunks.append(('text', '\n'.join(cur)))
    # host body: shift so top heading is h2
    hostlv = heading_levels(text.replace('\n', '\n'))
    # ignore headings inside inserts (they're separate files) -> host headings only from text chunks
    hl = [x for k, c in chunks if k == 'text' for x in heading_levels(c)]
    delta = (2 - min(hl)) if hl else 0
    last = 1; htmls = []
    for kind, c in chunks:
        if kind == 'text':
            c2 = shift_headings(c, delta)
            lv = heading_levels(c2)
            if lv: last = lv[-1]
            htmls.append(c2)
        else:
            stem, title = c
            if stem not in inserts:
                htmls.append(f'*[missing insert: {stem}]*'); continue
            _, body = parse(inserts[stem])
            lv = heading_levels(body)
            if not lv:
                body = f'{"#"*min(6,last+1)} {title}\n\n' + body
            else:
                body = shift_headings(body, (last + 1) - min(lv))
            htmls.append(body)
    return htmls

for key in order:
    meta, text = parse(files[key])
    title = meta.get('title', key)
    pid = 'page-' + slugify(key)
    pageheads[key] = {}
    parts = build_body(text)
    body = ''
    for ch in parts:
        h = convert_chunk(ch)
        h = assign_heading_ids(h, used_ids, pageheads[key])
        body += h
    cat = meta.get('category', ''); tags = [t.strip() for t in meta.get('tags','').strip('[]').split(',') if t.strip()]
    mh = ''
    if cat: mh += f'<span class="cat">{html.escape(cat)}</span>'
    if tags: mh += '<span class="tags">' + ' '.join(f'#{html.escape(t)}' for t in tags) + '</span>'
    pages[key] = dict(id=pid, title=title, body=body, meta=mh, appendix=(key in APPENDIX))

# ---------- resolve links ----------
allids = used_ids
pagekeys = {k.lower(): k for k in pages}
missing = set(); resolved = 0
def resolve(m):
    global resolved
    target = html.unescape(m.group(1)); label = m.group(2)
    pg, _, frag = target.partition('#')
    k = pagekeys.get(pg.strip().lower())
    if k is None and not pg.strip(): k = None
    if k is None:
        missing.add(pg)
        return f'<span class="missing" title="Page not present in vault">{label}</span>'
    resolved += 1
    if frag:
        hid = pageheads[k].get(slugify(frag))
        if hid: return f'<a class="wikilink" href="#{hid}">{label}</a>'
    return f'<a class="wikilink" href="#{pages[k]["id"]}">{label}</a>'
for p in pages.values():
    p['body'] = re.sub(r'<a class="wikilink" data-target="([^"]*)">(.*?)</a>', resolve, p['body'])
    # local #anchors: make sure they exist
    def anch(m):
        a = m.group(1)
        return m.group(0) if a in allids or a.startswith(('fn','page-')) else m.group(0)
    p['body'] = p['body']

# TOC (h1 pages + h2 inside)
toc = ['<ol class="toc">']
for key in order:
    p = pages[key]
    toc.append(f'<li class="t1"><a href="#{p["id"]}">{html.escape(p["title"])}</a>')
    subs = re.findall(r'<h2 id="([^"]+)">(.*?)</h2>', p['body'], re.S)
    if subs:
        toc.append('<ol>')
        for hid, t in subs:
            toc.append(f'<li class="t2"><a href="#{hid}">{re.sub("<[^>]+>","",t)}</a></li>')
        toc.append('</ol>')
    toc.append('</li>')
toc.append('</ol>')

css = '''
@page { size: A4; margin: 24mm 22mm 24mm 22mm;
  @bottom-center { content: counter(page); font: 9pt "DejaVu Serif", serif; color: #8a7a4a; }
  @top-right { content: string(pagetitle); font: italic 8.5pt "DejaVu Serif", serif; color: #8a8f99; } }
@page :first { @bottom-center { content: none } @top-right { content: none } margin: 0; }
@page toc { @top-right { content: none } }
body { font-family: "Spectral","Noto Serif","Liberation Serif","DejaVu Serif",serif; font-size: 10.5pt; line-height: 1.55; color: #232a33; }
.cover { page-break-after: always; height: 297mm; background: #232a33; color: #e9dfc2; text-align: center; }
.cover .in { padding-top: 95mm; }
.cover h1 { font-family: "Cinzel","DejaVu Serif",serif; font-size: 44pt; letter-spacing: .25em; font-weight: normal; color: #c9a95c; margin: 0 0 6mm; text-transform: uppercase; border: 0; }
.cover .sub { font-size: 13pt; letter-spacing: .15em; color: #b9b49f; }
.cover .rule { width: 40mm; height: 1px; background: #c9a95c; margin: 10mm auto; }
.cover .date { margin-top: 90mm; font-size: 9pt; color: #8a8f99; }
h1, h2, h3, h4, h5, h6 { font-family: "Cinzel","DejaVu Serif",serif; color: #2c3744; line-height: 1.25; font-weight: bold; }
section.page { page-break-before: always; }
section.page > h1 { string-set: pagetitle content(); font-size: 22pt; letter-spacing: .06em; color: #232a33; border-bottom: 1.5px solid #c9a95c; padding-bottom: 3mm; margin: 0 0 3mm; bookmark-level: 1; }
h2 { font-size: 15pt; margin: 9mm 0 3mm; color: #3a4757; bookmark-level: 2; }
h3 { font-size: 12.5pt; margin: 6mm 0 2mm; bookmark-level: 3; color: #4a586a; }
h4 { font-size: 11pt; margin: 5mm 0 2mm; bookmark-level: 4; }
h5, h6 { font-size: 10.5pt; bookmark-level: 5; }
h2, h3, h4 { page-break-after: avoid; }
.meta { font-size: 8.5pt; color: #8a8f99; margin-bottom: 7mm; }
.meta .cat { margin-right: 6mm; font-variant: small-caps; letter-spacing: .05em; color: #8a7a4a; }
p { margin: 0 0 3mm; text-align: justify; hyphens: auto; orphans: 3; widows: 3; }
a { color: #8a6a1c; text-decoration: none; border-bottom: .6pt solid #d6c28a; }
a.wikilink { color: #8a6a1c; }
.missing { color: #8a8f99; border-bottom: .6pt dotted #aab0b9; }
figure { margin: 5mm auto; text-align: center; page-break-inside: avoid; }
figure img { max-width: 100%; max-height: 95mm; }
blockquote { margin: 3mm 0 3mm 4mm; padding-left: 4mm; border-left: 2px solid #c9a95c; color: #4a525e; }
.footnote { font-size: 8.8pt; color: #3d4652; margin-top: 8mm; }
.footnote hr { border: 0; border-top: .6pt solid #c9a95c; width: 30mm; margin: 0 0 3mm; }
.footnote p { text-align: left; margin-bottom: 1.5mm; }
sup a { border: 0; }
ol, ul { margin: 0 0 3mm; }
code { font-size: 9pt; background: #f1ede0; padding: 0 1mm; }
table { border-collapse: collapse; } td, th { border: .5pt solid #bbb; padding: 1mm 2mm; }
.tocpage { page: toc; page-break-before: always; }
.tocpage h1 { font-size: 22pt; letter-spacing: .08em; border-bottom: 1.5px solid #c9a95c; padding-bottom: 3mm; bookmark-level: none; }
ol.toc, ol.toc ol { list-style: none; padding: 0; margin: 0; }
ol.toc li a { display: block; border: 0; color: #232a33; }
ol.toc li a::after { content: leader('.') target-counter(attr(href), page); color: #8a7a4a; }
li.t1 { margin-top: 3.5mm; font-weight: bold; font-family: "Cinzel","DejaVu Serif",serif; font-size: 10.5pt; }
li.t2 { margin-left: 7mm; font-weight: normal; font-family: "Spectral","Noto Serif","DejaVu Serif",serif; font-size: 9.5pt; color: #4a525e; }
section.page.appendix > h1::before { content: "Appendix · "; color: #8a7a4a; font-size: .6em; letter-spacing: .15em; display: block; text-transform: uppercase; }
'''

doc = ['<html><head><meta charset="utf-8"><title>' + html.escape(V.name) + '</title>',
       f'<style>{css}</style></head><body>',
       '<div class="cover"><div class="in"><h1>' + html.escape(V.name) + '</h1><div class="rule"></div>'
       f'<div class="date">Chronicler vault export · {datetime.date.today():%B %d, %Y}</div></div></div>',
       '<section class="tocpage"><h1>Contents</h1>' + '\n'.join(toc) + '</section>']
for key in order:
    p = pages[key]
    doc.append(f'<section class="page{" appendix" if p["appendix"] else ""}" id="{p["id"]}"><h1>{html.escape(p["title"])}</h1>'
               f'<div class="meta">{p["meta"]}</div>{p["body"]}</section>')
doc.append('</body></html>')
final = '\n'.join(doc)

# sanity: every internal href has a target
ids = set(re.findall(r'\sid="([^"]+)"', final))
bad = [h for h in re.findall(r'href="#([^"]+)"', final) if h not in ids]
print('resolved wikilinks:', resolved, '| missing pages:', sorted(missing), '| broken internal hrefs:', bad)

HTML(string=final, base_url=str(OUT)).write_pdf(str(PDF_PATH))
print('wrote', PDF_PATH)
