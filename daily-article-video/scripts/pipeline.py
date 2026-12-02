#!/usr/bin/env python3
"""Reusable media preparation/rendering; editorial review and publishing are agent steps."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import urllib.error
import urllib.request
import uuid
from PIL import Image, ImageDraw, ImageFont, ImageOps

FONT = os.environ.get('DAILY_VIDEO_FONT', '/System/Library/Fonts/STHeiti Medium.ttc')
CARD_FONT = os.environ.get('DAILY_VIDEO_CARD_FONT', '/System/Library/Fonts/Hiragino Sans GB.ttc')
# Defaults verified on IMG_6692 (2026-10-13): platform UI covers the lower quarter of a portrait frame.
CAPTION_Y = 0.69
ANNOTATION_Y = 0.54
SAFE_BOTTOM = 0.75
HDR_TRANSFERS = {'arib-std-b67', 'smpte2084'}
# Cover text sits on the chest like captions: large two-tone title, may graze the chin, never the mouth.
COVER_SIZE = (1080, 1440)
COVER_Y = 0.64
COVER_FONT = 132
COVER_MIN_FONT = 112
COVER_BOTTOM = 0.95
# Landscape sources: Xiaohongshu shows the cover 4:3 (checked 2026-11-15); Channels' crop is unverified, so every
# glyph stays inside the centre 3:4 band. Chest room is shorter, hence a smaller bold title packed tighter.
COVER_LAND_SIZE = (1440, 1080)
COVER_LAND_Y = 0.66
COVER_LAND_FONT = 112
COVER_LAND_MIN_FONT = 100
# Filler and stand-alone disclaimers that pushed earlier cards toward restating or hedging instead of explaining.
CHUNK_SECONDS = 30
RENDER_WORKERS = 1  # measured 2026-11-30: 28 s per 4K chunk alone, 44 s with 2, 54 s with 3
ENCODE = ['-c:v', 'libx264', '-preset', 'veryfast', '-crf', '20', '-pix_fmt', 'yuv420p']
VAGUE_NOTE = re.compile(r'不等于|并不(意味|代表|等同)|并非|仍(需|是|待)|尚(需|未|待)|有待|需要.{0,8}验证|进一步研究|因人而异|'
                        r'各有侧重|取决于|值得注意|重要(意义|作用)|密切相关|一定程度|这是.{0,6}(假说|设想|推测)|(本期|这里).{0,4}(设想|提出)')

def run(args, **kwargs):
    return subprocess.run([str(x) for x in args], check=True, **kwargs)

def read(path):
    return json.loads(Path(path).read_text())

def write(path, value):
    # Atomic replace, so an interrupted run never leaves a truncated JSON that later steps trust.
    path = Path(path)
    tmp = path.with_name(path.name+'.tmp')
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2))
    tmp.replace(path)

def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024*1024), b''):
            digest.update(chunk)
    return digest.hexdigest()

def probe(path):
    return json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_format', '-show_streams', '-of', 'json', str(path)]))

def credentials():
    """Read local configuration; environment values take precedence. Never log values."""
    path = Path(os.environ.get('VOLC_CONFIG_FILE', str(Path.home() / '.config/volc.env'))).expanduser()
    env = {}
    if path.is_file():
        for line in path.read_text().splitlines():
            if '=' in line and not line.lstrip().startswith('#'):
                k, v = line.split('=', 1)
                env[k.strip()] = v.strip().strip('"\'')
    env.update({k: v for k, v in os.environ.items() if k.startswith('VOLC_')})
    fields = ('VOLC_API_KEY', 'VOLC_ACCESS_KEY', 'VOLC_APP_ID')
    for key in fields:
        value = env.get(key, '').strip()
        if not value or value.upper().startswith(('YOUR_', 'REPLACE_', '<')):
            env.pop(key, None)
    if not env.get('VOLC_API_KEY') and not all(env.get(k) for k in ('VOLC_ACCESS_KEY', 'VOLC_APP_ID')):
        raise RuntimeError('ASR not configured: set VOLC_API_KEY, or legacy VOLC_APP_ID + VOLC_ACCESS_KEY. See INSTALL.md / ASR_SETUP.md.')
    env['VOLC_RESOURCE_ID'] = env.get('VOLC_RESOURCE_ID', '').strip() or 'volc.bigasr.auc_turbo'
    return env


def asr_headers(env):
    headers = {'Content-Type': 'application/json', 'X-Api-Resource-Id': env['VOLC_RESOURCE_ID'],
               'X-Api-Request-Id': str(uuid.uuid4()), 'X-Api-Sequence': '-1'}
    if env.get('VOLC_API_KEY'):
        headers['X-Api-Key'] = env['VOLC_API_KEY']
    else:
        headers['X-Api-App-Key'] = env['VOLC_APP_ID']
        headers['X-Api-Access-Key'] = env['VOLC_ACCESS_KEY']
    return headers

def transcribe(audio, dest):
    if dest.exists():
        return read(dest)
    env = credentials()
    body = {'user': {'uid': 'daily-article-video'},
            'audio': {'data': base64.b64encode(audio.read_bytes()).decode(), 'format': 'mp3'},
            'request': {'model_name': 'bigmodel', 'enable_itn': True, 'enable_punc': True,
                        'show_utterances': True, 'enable_speaker_info': True}}
    headers = asr_headers(env)
    req = urllib.request.Request('https://openspeech.bytedance.com/api/v3/auc/bigmodel/recognize/flash',
                                 data=json.dumps(body).encode(), headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=600) as response:
            code = response.headers.get('X-Api-Status-Code', '20000000')
            result = json.loads(response.read())
    except urllib.error.HTTPError as error:
        raise RuntimeError(f'ASR HTTP {error.code}; status={error.headers.get("X-Api-Status-Code")}; '
                           f'provider request rejected. Check ASR_SETUP.md. No render or publish.')
    except urllib.error.URLError as error:
        raise RuntimeError(f'ASR request failed: {error.reason}. No render or publish.')
    if code != '20000000' or not result.get('result', {}).get('utterances'):
        raise RuntimeError(f'ASR status={code}; no valid utterances. Check ASR_SETUP.md. No render or publish.')
    write(dest, result)
    return result

def speech_spans(utterances):
    """Word-level spans when ASR provides them (pauses inside an utterance count); utterance spans otherwise."""
    spans = []
    for u in utterances:
        words = [(w['start_time']/1000, w['end_time']/1000) for w in u.get('words', [])
                 if w.get('start_time', -1) >= 0 and w.get('end_time', -1) > w['start_time']]
        spans.extend(words or [(u['start'], u['end'])])
    return sorted(spans)

def pause_candidates(utterances, silences, duration, minimum=0.9, pad=0.2):
    """All speech-free gaps >= minimum for review; cuts only where acoustic silence confirms them, padded on both sides."""
    gaps, cursor = [], 0.0
    for a, b in speech_spans(utterances):
        if a-cursor >= minimum:
            gaps.append((cursor, a))
        cursor = max(cursor, b)
    if duration-cursor >= minimum:
        gaps.append((cursor, duration))
    candidates, cuts = [], []
    for c, d in gaps:
        overlap = [(max(a, c), min(b, d)) for a, b in silences if min(b, d) > max(a, c)]
        candidates.append({'start': round(c, 3), 'end': round(d, 3), 'gap': round(d-c, 3),
                           'acoustic_silence': round(sum(b-a for a, b in overlap), 3)})
        for a, b in overlap:
            lo, hi = a+pad, b-pad
            if hi-lo >= 0.5:
                cuts.append([round(lo, 4), round(hi, 4)])
    return candidates, cuts

def prepare(source, job, allow_long=False):
    source = source.resolve(strict=True)
    work = job / 'work'
    work.mkdir(parents=True, exist_ok=True)
    fingerprint = sha256_file(source)
    if (job / 'source.json').exists() and read(job / 'source.json')['sha256'] != fingerprint:
        raise ValueError('Job directory belongs to another input. Choose a fresh directory.')
    info = probe(source)
    duration = float(info['format']['duration'])
    if duration > 930 and not allow_long:
        raise ValueError('Video exceeds this 2–15 minute workflow; inspect it, then rerun with --allow-long only if the user approves.')
    video = next((s for s in info['streams'] if s['codec_type'] == 'video'), None)
    if video is None:
        raise ValueError('Source has no video stream.')
    if not any(s['codec_type'] == 'audio' for s in info['streams']):
        write(job/'input-check.json', {'status':'blocked', 'reason':'Source has no audio stream', 'duration':duration})
        raise ValueError('Source has no audio stream. Need audible original or matching separate recording.')
    transfer = video.get('color_transfer')
    write(job / 'source.json', {'path': str(source), 'sha256': fingerprint, 'duration': duration,
                                'hdr_transfer': transfer if transfer in HDR_TRANSFERS else None, 'probe': info})
    audio = work / 'audio.mp3'
    if not audio.exists():
        partial = work / 'audio.partial.mp3'
        run(['ffmpeg', '-v', 'error', '-i', source, '-vn', '-ac', '1', '-ar', '16000', '-b:a', '64k', '-y', partial])
        partial.replace(audio)
    levels = subprocess.run(['ffmpeg', '-hide_banner', '-i', str(source), '-vn', '-af', 'astats=metadata=0:reset=0',
                             '-f', 'null', '-'], capture_output=True, text=True, check=True).stderr
    peaks = re.findall(r'Peak level dB: ([^\n]+)', levels)
    if peaks and all(p.strip() == '-inf' for p in peaks):
        write(job/'input-check.json', {'status':'blocked', 'reason':'Source audio samples are all zero', 'duration':duration})
        raise ValueError('Source audio is completely silent. Need audible original or matching separate recording.')
    raw = transcribe(audio, work / 'asr.json')
    utterances = [{'id': i, 'start': u['start_time']/1000, 'end': u['end_time']/1000,
                   'text': u['text'], 'words': u.get('words', [])}
                  for i, u in enumerate(raw['result']['utterances'])]
    write(work / 'transcript.json', utterances)
    (work / 'transcript.txt').write_text('\n'.join(f"{u['id']} [{u['start']:.2f}–{u['end']:.2f}] {u['text']}" for u in utterances))
    detected = subprocess.run(['ffmpeg', '-hide_banner', '-i', str(audio), '-af', 'silencedetect=noise=-35dB:d=0.9',
                               '-f', 'null', '-'], capture_output=True, text=True, check=True).stderr
    silences = []
    start = None
    for line in detected.splitlines():
        if 'silence_start:' in line:
            start = max(0.0, float(re.search(r'silence_start: (-?[0-9.]+)', line)[1]))
        if 'silence_end:' in line and start is not None:
            end = float(re.search(r'silence_end: (-?[0-9.]+)', line)[1])
            silences.append([start, end])
            start = None
    if start is not None:
        silences.append([start, duration])
    candidates, cuts = pause_candidates(utterances, silences, duration)
    write(work / 'silences.json', silences)
    write(work / 'pause-candidates.json', candidates)
    write(work / 'suggested-cuts.json', cuts)
    for t in (1, duration/3, duration*2/3):
        run(['ffmpeg', '-v', 'error', '-ss', str(t), '-i', source, '-frames:v', '1', '-vf', 'scale=540:-2', '-y', work / f'frame-{int(t)}.jpg'])
    unconfirmed = sum(1 for c in candidates if c['acoustic_silence'] < 0.5)
    print(f'Prepared {len(utterances)} utterances, {len(cuts)} acoustic-confirmed cuts, '
          f'{unconfirmed} ASR-only pauses in pause-candidates.json to audition. Agent must review before render.')
    if transfer in HDR_TRANSFERS:
        print(f'Note: HDR source ({transfer}); output stays HDR-tagged 8-bit because this FFmpeg lacks zscale/libplacebo. Check cover and preview colors.')

def keep_ranges(duration, cuts):
    cursor, kept = 0.0, []
    for a, b in sorted(cuts):
        if not (cursor <= a < b <= duration):
            raise ValueError('Cuts overlap or are out of bounds')
        if a > cursor:
            kept.append((cursor, a))
        cursor = b
    if cursor < duration:
        kept.append((cursor, duration))
    if not kept:
        raise ValueError('No footage retained')
    # A retained segment shorter than one output frame (fps=30) yields an empty
    # video stream; ffmpeg's concat filter then waits forever instead of failing.
    for a, b in kept:
        if b - a < 1/30:
            raise ValueError(f'Retained segment {a}-{b} is shorter than one frame; '
                             f'extend the adjacent cut (a final cut must end exactly at duration {duration})')
    return kept

def mapped(t, kept):
    offset = 0.0
    for a, b in kept:
        if a <= t <= b:
            return offset+t-a
        offset += b-a
    raise ValueError(f'Subtitle timestamp falls within cut: {t}')

def clock(t):
    ms = round(t*1000)
    return f'{ms//3600000:02}:{ms//60000%60:02}:{ms//1000%60:02},{ms%1000:03}'

def wrap(text, font, maxwidth):
    lines, current = [], ''
    # a sign, opening bracket, range or percent mark stays with its number (-0.39 must never read as 0.39);
    # trailing ASCII punctuation stays attached to its word, so English lines never start with ';'.
    for token in re.findall(r'[(（]?(?:[负\-−+±](?=\d))?[A-Za-z0-9]+(?:[-–~.\'][A-Za-z0-9]+)*[;:,.!?)%％]*|\s+|.', text):
        if '\n' in token:
            if current:
                lines.append(current.rstrip())
                current = ''
            continue
        if font.getlength(token) > maxwidth:
            raise ValueError('Single word exceeds available text width')
        if current and font.getlength(current+token) > maxwidth:
            carry = ''
            # only carry a CJK character; carrying the last letter would split a Latin word (Stockfis|h).
            if token[0] in '，。、；：？！）】》’”' and len(current) > 1:
                tail = re.search(r'[(（]?(?:[负\-−+±](?=\d))?[A-Za-z0-9]+(?:[-–~.\'][A-Za-z0-9]+)*[%％)]*$', current)
                cut = tail.start() if tail else len(current)-1
                if cut > 0:
                    current, carry = current[:cut], current[cut:]
            lines.append(current.rstrip())
            current = carry
        if current or token.strip():
            current += token
    if current:
        lines.append(current)
    return lines

def orphan_tail(lines):
    """A wrapped block whose last line holds at most two visible characters (e.g. 「触。」「哈」)."""
    return len(lines) > 1 and len(re.sub(r'[\W_]+', '', lines[-1])) <= 2

def frame_size(source, work):
    """Displayed pixel dimensions after FFmpeg autorotation."""
    sample = work / 'size-frame.png'
    run(['ffmpeg', '-v', 'error', '-i', source, '-frames:v', '1', '-y', sample])
    with Image.open(sample) as frame:
        return frame.size

def require_resolution(plan, source_size, actual_size, label):
    if actual_size == source_size:
        return
    if plan.get('resolution_approval') == {
        'source': list(source_size), 'target': list(actual_size),
    }:
        return
    source = '×'.join(map(str, source_size))
    actual = '×'.join(map(str, actual_size))
    raise ValueError(f'{label} is {actual}, original is {source}. Use the original resolution '
                     'or record the user’s approval of the exact target in resolution_approval.')

def overlay_fonts(w, plan):
    scale = plan.get('annotation_scale', 1.0)
    caption_scale = plan.get('caption_scale', 1.0)
    return {'caption': ImageFont.truetype(FONT, max(26, round(w*0.049*caption_scale))),
            'note': ImageFont.truetype(CARD_FONT, round(w*0.042*scale)),
            'title': ImageFont.truetype(CARD_FONT, round(w*0.055*scale), index=1),
            'english': ImageFont.truetype(CARD_FONT, round(w*0.033*scale)),
            # English caption line (60% of the Chinese caption) and English card body.
            'caption_en': ImageFont.truetype(FONT, max(20, round(w*0.049*caption_scale*0.6))),
            'note_en': ImageFont.truetype(CARD_FONT, round(w*0.030*scale))}

def cap_text(c):
    """caption as one string, Chinese and English separated by a newline."""
    return c['text'] + ('\n' + c['en'] if c.get('en') else '')

@lru_cache(maxsize=16)
def font_codepoints(path, index):
    from fontTools.ttLib import TTFont
    with TTFont(path, fontNumber=index, lazy=True) as font:
        return frozenset(cp for table in font['cmap'].tables if table.isUnicode()
                         for cp, glyph in table.cmap.items() if glyph != '.notdef')

def validate_text_glyphs(text, font, label):
    """Pillow silently draws missing-glyph boxes; reject them before encoding."""
    supported = font_codepoints(str(font.path), font.index)
    missing = sorted({c for c in text if not c.isspace() and ord(c) not in supported})
    if missing:
        detail = ', '.join(f'{c!r} (U+{ord(c):04X})' for c in missing)
        raise ValueError(f'Unsupported glyphs in {label}: {detail}; use supported notation or a suitable font')

def draw_overlay(w, h, plan, fonts, texts, notes, label):
    """One transparent frame; raises on layout that would overflow, hit platform UI, or cover captions."""
    image = Image.new('RGBA', (w,h), (0,0,0,0))
    draw = ImageDraw.Draw(image)
    font = fonts['caption']
    caption_top = None
    for text in texts:
        text, _, en = text.partition('\n')
        validate_text_glyphs(text, font, f'caption at {label}')
        lines = wrap(text, font, w*0.83)
        if len(lines) > 2:
            raise ValueError(f'Caption exceeds two lines; split editorial caption: {text}')
        if orphan_tail(lines):
            raise ValueError(f'Caption leaves 1–2 characters on its last line; split or reword: {text}')
        step = round(font.size*1.35)
        y = h*plan.get('caption_y_fraction', CAPTION_Y)-(len(lines)-1)*step
        caption_top = y
        en_font = fonts['caption_en']
        if en:
            validate_text_glyphs(en, en_font, f'English caption at {label}')
            if len(wrap(en, en_font, w*0.9)) > 1:
                raise ValueError(f'English caption wraps; shorten it or split the caption: {en}')
        block_bottom = y+(len(lines)-1)*step+font.size+(font.size*0.2+en_font.size*1.1 if en else 0)
        if h > w and block_bottom > h*SAFE_BOTTOM:
            raise ValueError(f'Caption enters the bottom {1-SAFE_BOTTOM:.0%} covered by platform UI; lower caption_y_fraction')
        if block_bottom > h*0.985:
            raise ValueError(f'Bilingual caption extends below the frame; raise caption_y_fraction: {text}')
        for line in lines:
            draw.text((w/2,y), line, font=font, fill='white', anchor='mt', stroke_width=max(2,w//270), stroke_fill=(0,0,0,235))
            y += step
        if en:
            draw.text((w/2,y-step+font.size*1.2), en, font=en_font, fill=(225,225,225), anchor='mt', stroke_width=max(2,w//640), stroke_fill=(0,0,0,235))
    scale = plan.get('annotation_scale', 1.0)
    for note in notes:
        for field, role in (('title', 'title'), ('english', 'english'), ('text', 'note'), ('en_text', 'note_en')):
            validate_text_glyphs(note.get(field, ''), fonts[role], f'{note["title"]} {field} at {label}')
        x, y, pad = w*plan.get('annotation_x_fraction', 0.04), h*plan.get('annotation_y_fraction', ANNOTATION_Y), w*0.035*scale
        right = x+w*plan.get('annotation_width_fraction', 0.92)
        if right > w*0.99:
            raise ValueError(f'Term explanation "{note["title"]}" extends past the right edge')
        vertical_pad = pad if h >= w else h*0.028*scale
        title = note['title']
        english = note.get('english', '')
        inner = right-x-2*pad-w*0.008
        lines = wrap(note['text'], fonts['note'], inner)
        if len(lines) > 4:
            raise ValueError(f'Term explanation exceeds four lines: {title}')
        if orphan_tail(lines):
            raise ValueError(f'Term explanation "{title}" leaves 1–2 characters on its last line: {lines[-1]}; reword')
        title_width = fonts['title'].getlength(title)
        if title_width > inner:
            raise ValueError(f'Title of "{title}" is wider than the card; shorten it')
        english_below = title_width+w*0.02+fonts['english'].getlength(english) > inner
        english_lines = wrap(english,fonts['english'],inner) if english_below else []
        if len(english_lines) > 1:
            raise ValueError(f'English line of "{title}" wraps: {english_lines}; shorten it to fit one line')
        header_height = fonts['title'].size+8+len(english_lines)*fonts['english'].size*1.35
        body_y = y+vertical_pad+header_height+12
        en_body = wrap(note.get('en_text', ''), fonts['note_en'], inner) if note.get('en_text') else []
        if len(en_body) > 4:
            raise ValueError(f'English body of "{title}" exceeds four lines; shorten it')
        en_y = body_y+len(lines)*fonts['note'].size*1.45+fonts['note'].size*0.3
        bottom = (en_y+len(en_body)*fonts['note_en'].size*1.4 if en_body else body_y+len(lines)*fonts['note'].size*1.45)+vertical_pad
        if bottom > h:
            raise ValueError(f'Term explanation "{title}" extends below the frame')
        if caption_top is not None and bottom > caption_top-vertical_pad/2:
            raise ValueError(f'Term explanation "{title}" covers captions at {label}; lower annotation_y_fraction/annotation_scale or shorten text')
        draw.rounded_rectangle((x,y,right,bottom), radius=w*0.018, fill=(18,18,20,210))
        draw.rounded_rectangle((x,y,x+w*0.006,bottom), radius=w*0.003, fill=(125,211,252,255))
        text_x = x+pad+w*0.008
        draw.text((text_x,y+vertical_pad),title,font=fonts['title'],fill=(125,211,252),anchor='lt')
        if english_below:
            for j,line in enumerate(english_lines):
                draw.text((text_x,y+vertical_pad+fonts['title'].size+8+j*fonts['english'].size*1.35),line,font=fonts['english'],fill=(150,150,150),anchor='lt')
        else:
            draw.text((text_x+title_width+w*0.02,y+vertical_pad+fonts['title'].size-fonts['english'].size),english,font=fonts['english'],fill=(150,150,150),anchor='lt')
        for j,line in enumerate(lines):
            draw.text((text_x,body_y+j*fonts['note'].size*1.45),line,font=fonts['note'],fill=(255,255,255),anchor='lt')
        for j,line in enumerate(en_body):
            draw.text((text_x,en_y+j*fonts['note_en'].size*1.4),line,font=fonts['note_en'],fill=(190,190,190),anchor='lt')
    return image

def graphic_frames(job, plan, kept, w, h):
    """Optional single self-drawn animation: editorial `graphic` = {start, end (source seconds), frames (dir of
    NNNN.png RGBA, 30 fps, inside the job), x_fraction, y_fraction}. Returns its edited-timeline placement or None."""
    g = plan.get('graphic')
    if not g:
        return None
    paths = sorted((job/g['frames']).glob('[0-9][0-9][0-9][0-9].png'))
    a, b = mapped(g['start'], kept), mapped(g['end'], kept)
    if not paths or [p.name for p in paths] != [f'{i:04}.png' for i in range(len(paths))]:
        raise ValueError('graphic frames must be 0000.png, 0001.png, ... without gaps')
    if abs(b-a-(g['end']-g['start'])) > 0.001:
        raise ValueError('graphic spans a cut; move it or regenerate the frames')
    if abs(len(paths)/30-(b-a)) > 0.1:
        raise ValueError(f'graphic lasts {b-a:.2f}s but has {len(paths)} frames at 30 fps')
    for n in plan.get('annotations', []):
        if n['start'] < g['end'] and n['end'] > g['start']:
            raise ValueError(f'graphic overlaps term explanation "{n["title"]}"')
    with Image.open(paths[0]) as im:
        size = im.size
    # A frame-sized graphic is a full-screen cutaway; it is composited under the captions.
    x, y = (0, 0) if size == (w, h) else (round(w*g.get('x_fraction', 0.01)), round(h*g.get('y_fraction', 0.07)))
    fonts = overlay_fonts(w, plan)
    caption_top = h*plan.get('caption_y_fraction', CAPTION_Y)-(round(fonts['caption'].size*1.35)
                                                              if any(c['start'] < g['end'] and c['end'] > g['start']
                                                                     and len(wrap(c['text'], fonts['caption'], w*0.83)) > 1
                                                                     for c in plan['captions']) else 0)
    if size != (w, h) and (x < 0 or y < 0 or x+size[0] > w or y+size[1] > caption_top):
        raise ValueError('graphic leaves the frame or covers captions')
    return dict(start=a, end=b, x=x, y=y, pattern=job/g['frames']/'%04d.png', paths=paths, source_start=g['start'])

def plain(text):
    return re.sub(r'[\W_]+', '', text).lower()

def audit_annotations(plan):
    """Mechanical floor for explanation cards; the information-gain review in the skill still decides."""
    problems = []
    for note in plan.get('annotations', []):
        heard = plain(''.join(c['text'] for c in plan['captions'] if c['end'] > note['start']-15 and c['start'] < note['start']+5))
        anchor = plain(note.get('spoken', ''))
        if not anchor or anchor not in heard:
            problems.append(f'"{note["title"]}": spoken must quote the caption words it explains (15 s before to 5 s after start)')
        hits = [m.group(0) for m in VAGUE_NOTE.finditer(note['text'])]
        if hits:
            problems.append(f'"{note["title"]}": filler or stand-alone disclaimer {hits}; state the fact with its exact subject instead')
    if problems:
        raise ValueError('Explanation cards fail audit:\n'+'\n'.join(problems))

def cover_frame(src, plan, job):
    """Clean RGB frame for the cover: an ICC-tagged still (HDR forceSDR export) converted to sRGB, else an FFmpeg grab."""
    if plan.get('cover_frame'):
        frame = Image.open(job / plan['cover_frame'])
        if frame.info.get('icc_profile'):
            from PIL import ImageCms
            import io
            frame = ImageCms.profileToProfile(frame, ImageCms.ImageCmsProfile(io.BytesIO(frame.info['icc_profile'])),
                                              ImageCms.createProfile('sRGB'), outputMode='RGB')
        return frame.convert('RGB')
    grab = job / 'work' / 'cover-frame.jpg'
    run(['ffmpeg', '-v', 'error', '-ss', str(plan.get('cover_time',1)), '-i', src['path'], '-frames:v', '1', '-y', grab])
    with Image.open(grab) as frame:
        return frame.convert('RGB')

def compose_cover(frame, plan):
    """Cover with the title on the chest: first line white, later lines yellow, centred clear of corner icons.
    Portrait sources give 3:4; landscape sources give 4:3 with the text kept inside the centre 3:4 band."""
    landscape = frame.width > frame.height
    w, h = COVER_LAND_SIZE if landscape else COVER_SIZE
    cover = ImageOps.fit(frame, (w, h), centering=(0.5, plan.get('cover_crop_y', 0))).convert('RGBA')
    if landscape:
        size, min_size, weight = max(COVER_LAND_MIN_FONT, plan.get('cover_font_px', COVER_LAND_FONT)), COVER_LAND_MIN_FONT, 2
        max_width, default_y, line_gap, pad_ratio = h*0.75*0.97, COVER_LAND_Y, 1.2, 0.26
    else:
        size = round(w*plan.get('cover_font_fraction', COVER_FONT/1080))
        min_size, weight = COVER_MIN_FONT, 2
        max_width, default_y, line_gap, pad_ratio = w*0.86, COVER_Y, 1.28, 0.32
    lines = [line for line in plan['cover_title'].split('\n') if line.strip()]
    if len(lines) > 2:
        raise ValueError('Cover title allows at most two lines: topic, then hook')
    font = ImageFont.truetype(CARD_FONT, size, index=weight)
    validate_text_glyphs(plan['cover_title'], font, 'cover title')
    while max(font.getlength(line) for line in lines) > max_width and size > min_size:
        size -= 2
        font = ImageFont.truetype(CARD_FONT, size, index=weight)
    if max(font.getlength(line) for line in lines) > max_width:
        raise ValueError(f'Cover line too long even at {min_size}px; shorten to about 7 characters per line')
    step, pad = round(size*line_gap), round(size*pad_ratio)
    top = round(h*plan.get('cover_y_fraction', default_y))
    bottom = top+len(lines)*step-(step-size)+2*pad
    if bottom > h*COVER_BOTTOM:
        raise ValueError('Cover title runs off the bottom; use a smaller cover_y_fraction or move the face up with cover_crop_y')
    width = max(font.getlength(line) for line in lines)+(2*round(size*0.3) if landscape else 2.4*pad)
    panel = Image.new('RGBA', cover.size, (0,0,0,0))
    pen = ImageDraw.Draw(panel)
    pen.rounded_rectangle(((w-width)/2, top, (w+width)/2, bottom), radius=round(size*0.28), fill=(14,16,20,190))
    for i, line in enumerate(lines):
        pen.text((w/2, top+pad+i*step), line, font=font, anchor='mt', fill=(255,255,255) if i == 0 else (255,214,64),
                 stroke_width=max(2, size//40), stroke_fill=(0,0,0,255))
    return Image.alpha_composite(cover, panel).convert('RGB')

def make_cover(src, plan, job):
    from PIL import ImageCms
    srgb = ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes()
    cover = compose_cover(cover_frame(src, plan, job), plan)
    cover.save(job / 'cover.jpg', quality=95, icc_profile=srgb)
    # Feed-tile size preview for the legibility and face check.
    cover.resize((cover.width//4, cover.height//4), Image.LANCZOS).save(job / 'work' / 'cover-small.jpg', quality=90)
    center = job / 'work' / 'cover-center-3x4.jpg'
    if cover.width > cover.height:
        # How the 4:3 cover looks if a platform crops it to a centred 3:4 tile.
        side = (cover.width - cover.height*3//4)//2
        cover.crop((side, 0, cover.width-side, cover.height)).resize((270, 360), Image.LANCZOS).save(center, quality=90)
    else:
        center.unlink(missing_ok=True)

def require_title_approval(plan):
    cover_title = plan.get('cover_title')
    platform_titles = {platform: copy.get('title') for platform, copy in plan.get('platforms', {}).items()}
    titles = [cover_title, *platform_titles.values()]
    if not platform_titles or any(not isinstance(title, str) or not title.strip() for title in titles):
        raise ValueError('A cover title and platform titles are required')
    if plan.get('title_approval') != {'cover_title': cover_title, 'platform_titles': platform_titles}:
        raise ValueError('Wait for the user to confirm the exact cover and platform titles before rendering')
    if 'wechat_channels' in platform_titles:
        problem = wechat_short_title_problem(platform_titles['wechat_channels'])
        if problem:
            raise ValueError(f'WeChat Channels short title: {problem}; propose a compliant title to the user')


# 视频号助手发表页实测（2026-11-16）：短标题6–16字；符号仅支持书名号、引号、冒号、加号、问号、百分号、摄氏度，逗号用空格代替。
WECHAT_SHORT_TITLE_SYMBOLS = set('《》“”‘’"\'：:+＋？?%％℃ ')


def wechat_short_title_problem(title):
    if not 6 <= len(title) <= 16:
        return f'needs 6-16 characters, got {len(title)}'
    bad = sorted({ch for ch in title if not ch.isalnum() and ch not in WECHAT_SHORT_TITLE_SYMBOLS})
    if bad:
        return 'unsupported symbols ' + ''.join(bad) + ' (use a space instead of a comma)'
    return None


# --- Caption draft: one line per caption, cut at word timestamps (never at a guessed time) ---
SENTENCE_END = '，。？！；,.?!;'
FILLERS = re.compile(r'[呃嗯][，,]?')
PROTECTED_TERMS = ('神经元', '神经科学', '神经节', '神经递质', '连接组', '突触', '多巴胺', '光遗传学', '计算神经', '大语言模型',
                   '反向传播', '强化学习', '后训练', '预训练', '阿尔茨海默', '帕金森', '海马体', '前额叶', '脑机接口',
                   '睡眠', '记忆', '意识', '实验', '研究', '模型', '数据', '论文')
GOOD_STARTS = ('然后', '就是', '因为', '所以', '但是', '或者', '比如', '当然', '而且', '如果', '那么', '也就是', '从而',
               '相对', '相比', '还是', '不过', '其实', '这个', '那个', '一个', '他们', '我们', '它们')

def caption_fixes(job):
    """work/caption-fixes.json: {"replace": [["ASR text", "correct text"], ...]} applied in order."""
    path = job/'work'/'caption-fixes.json'
    return read(path).get('replace', []) if path.exists() else []

def clean_caption(text, fixes):
    text = FILLERS.sub('', text)
    for wrong, right in fixes:
        text = text.replace(wrong, right)
    return re.sub(r'\s+', ' ', text).strip().strip('，。,、 ')

def _good_break(tokens, k):
    """True when splitting before tokens[k] keeps words intact: after punctuation/space or a particle,
    or before a common clause opener; never between two Latin words joined by a space."""
    prev, nxt = tokens[k-1][0], tokens[k][0]
    if prev in SENTENCE_END+'、：:':
        return True
    if prev == ' ':
        left = tokens[k-2][0] if k >= 2 else ''
        return not (left[-1:].isascii() and left[-1:].isalpha() and nxt[:1].isascii() and nxt[:1].isalpha())
    if nxt[:1].isascii() and nxt[:1].isalnum() and prev[-1:].isascii() and prev[-1:].isalnum():
        return False
    rest = ''.join(t for t, _ in tokens[k:])
    return prev[-1:] in '的了哈吗呢吧啊' or rest.startswith(GOOD_STARTS)

def draft_captions(job):
    """work/captions-draft.json from the word-level transcript; the agent still proofreads every line."""
    plan = read(job/'editorial.json') if (job/'editorial.json').exists() else {}
    src = read(job/'source.json')
    cuts = plan.get('cuts', [])
    fixes = caption_fixes(job)
    w, _ = frame_size(Path(src['path']), job/'work')
    font = overlay_fonts(w, plan)['caption']
    limit = w*0.83
    fits = lambda text: len(wrap(text, font, limit)) <= 1
    # Never split inside a term: built-ins, every corrected ASR term, and card titles/anchors already written.
    terms = set(PROTECTED_TERMS) | {right for _, right in fixes if len(right) > 1}
    terms |= {n.get(key, '') for n in plan.get('annotations', []) for key in ('title', 'spoken') if len(n.get(key, '')) > 1}
    in_cut = lambda a, b: any(a < y and b > x for x, y in cuts)
    pieces, flagged = [], []
    def emit(tokens, uid):
        idx = [i for _, i in tokens if i is not None]
        if idx:
            pieces.append({'tokens': tokens, 'uid': uid})
    def split(tokens, uid, words):
        text = clean_caption(''.join(t for t, _ in tokens), fixes)
        if fits(text) or sum(1 for _, i in tokens if i is not None) < 2:
            emit(tokens, uid); return
        best = None
        for k in range(1, len(tokens)):
            if tokens[k][1] is None:
                continue
            a = len(clean_caption(''.join(t for t, _ in tokens[:k]), fixes))
            b = len(clean_caption(''.join(t for t, _ in tokens[k:]), fixes))
            good = _good_break(tokens, k)
            joined, cut_at = ''.join(t for t, _ in tokens), len(''.join(t for t, _ in tokens[:k]))
            inside = any(m.start() < cut_at < m.end() for term in terms for m in re.finditer(re.escape(term), joined))
            good = good and not inside
            score = abs(a-b) + (0 if good else 8) + (30 if inside else 0) + (20 if min(a, b) < 4 else 0)
            if best is None or score < best[0]:
                best = (score, k, good)
        if not best[2]:
            flagged.append(clean_caption(''.join(t for t, _ in tokens), fixes))
        split(tokens[:best[1]], uid, words); split(tokens[best[1]:], uid, words)
    for uid, utt in enumerate(read(job/'work'/'transcript.json')):
        words = [w_ for w_ in utt['words'] if w_['text'].strip()]
        text, k, wi, cur, segments = utt['text'], 0, 0, [], []
        while k < len(text):
            c = text[k]
            if wi >= len(words) or not text.startswith(words[wi]['text'], k):
                cur.append((c, None))
                if c in SENTENCE_END:
                    segments.append(cur); cur = []
                k += 1
                continue
            word = words[wi]
            if in_cut(word['start_time']/1000, word['end_time']/1000):
                if cur: segments.append(cur); cur = []   # a cut is always a caption boundary
            else:
                cur.append((word['text'], wi))
            k += len(word['text']); wi += 1
        if cur:
            segments.append(cur)
        for seg in segments:
            split(seg, uid, words)
        for piece in pieces:
            if piece['uid'] == uid and 'words' not in piece:
                piece['words'] = words
    captions = []
    for piece in pieces:
        idx = [i for _, i in piece['tokens'] if i is not None]
        a, b = piece['words'][idx[0]]['start_time']/1000, piece['words'][idx[-1]]['end_time']/1000
        raw = ''.join(t for t, _ in piece['tokens'])
        prev = captions[-1] if captions else None
        if prev and prev['uid'] == piece['uid'] and a-prev['end'] < 0.6 and not in_cut(prev['end'], a) \
                and fits(clean_caption(prev['raw']+raw, fixes)):
            prev['raw'] += raw; prev['end'] = b
        else:
            captions.append({'start': a, 'end': b, 'raw': raw, 'uid': piece['uid']})
    out = []
    for c in captions:
        text = clean_caption(c['raw'], fixes)
        if text:
            out.append({'start': round(c['start'], 2), 'end': round(c['end'], 2), 'text': text})
    write(job/'work'/'captions-draft.json', out)
    multi = [c['text'] for c in out if not fits(c['text'])]
    print(json.dumps({'captions': len(out), 'still_two_lines': multi, 'split_mid_word_check': flagged},
                     ensure_ascii=False, indent=1))
    print('Draft written to work/captions-draft.json. Proofread every line against audio/sources, then copy into '
          'editorial.json captions; add recurring ASR fixes to work/caption-fixes.json and re-run.')
    return out


def build(job):
    """Everything before the encode: validation, every overlay frame, the cover and the SRT. Takes seconds."""
    src = read(job / 'source.json')
    plan = read(job / 'editorial.json')
    if plan.get('reviewed') is not True or not plan.get('source_evidence') or not plan.get('captions'):
        raise ValueError('Editorial review, source evidence, and timed captions are required')
    require_title_approval(plan)
    for path in (FONT, CARD_FONT):
        if not Path(path).is_file():
            raise RuntimeError(f'Font missing: {path}')
    audit_annotations(plan)
    cuts = plan.get('cuts', [])
    kept = keep_ranges(src['duration'], cuts)
    for cap in plan['captions']:
        if any(cap['start'] < b and cap['end'] > a for a,b in cuts):
            raise ValueError('A cut overlaps a spoken caption; review the edit timeline')
    work = job / 'work'
    work.mkdir(exist_ok=True)
    captions = []
    last = 0.0
    for cap in plan['captions']:
        a, b = mapped(cap['start'], kept), mapped(cap['end'], kept)
        if not (a >= last-0.001 and b > a and cap['text'].strip()):
            raise ValueError('Captions must be non-overlapping, nonempty, and increasing')
        last = b
        captions.append((a, b, cap_text(cap)))
    annotations = sorted(((mapped(note['start'], kept), mapped(note['end'], kept), note)
                          for note in plan.get('annotations', [])), key=lambda item: item[0])
    for (a, b, note), (c, _, nxt) in zip(annotations, annotations[1:]+[(float('inf'), 0, None)]):
        if b <= a:
            raise ValueError(f'Term explanation "{note["title"]}" must end after it starts')
        if nxt is not None and c < b:
            raise ValueError(f'Term explanations overlap: "{note["title"]}" and "{nxt["title"]}"')
    # render_input: an SDR conversion inside the job (HDR sources); source.json keeps the original for cleanup.
    original = Path(src['path'])
    footage = job/plan['render_input'] if plan.get('render_input') else original
    w, h = frame_size(footage, work)
    source_size = (w, h) if footage == original else frame_size(original, work)
    require_resolution(plan, source_size, (w, h), 'Render input')
    if w % 2 or h % 2:
        raise ValueError('The delivery encoder requires even dimensions. Confirm a compatible '
                         'resolution with the user before resizing the render input.')
    fonts = overlay_fonts(w, plan)
    graphic = graphic_frames(job, plan, kept, w, h)
    duration = sum(b-a for a,b in kept)
    # Build and validate every overlay and the cover before the long encode, so layout errors fail fast.
    images = work / 'captions'
    images.mkdir(exist_ok=True)
    for stale in images.glob('*.png'):
        stale.unlink()
    Image.new('RGBA', (w,h), (0,0,0,0)).save(images / 'blank.png')
    timeline = []
    boundaries = sorted({0.0, duration, *[t for a,b,_ in captions for t in (a,b)],
                         *[t for a,b,_ in annotations for t in (a,b)]})
    for i, (a,b) in enumerate(zip(boundaries, boundaries[1:])):
        midpoint = (a+b)/2
        image = draw_overlay(w, h, plan, fonts, [t for s,e,t in captions if s <= midpoint < e],
                             [n for s,e,n in annotations if s <= midpoint < e], f'{midpoint:.2f}s (edited)')
        name = f'c{i:04}.png'
        image.save(images / name)
        if b-a > 0.00001:
            timeline.append((a, b, (images/name).resolve()))
    make_cover(src, plan, job)
    (job / 'subtitles.srt').write_text('\n\n'.join(f'{i}\n{clock(a)} --> {clock(b)}\n{t}' for i, (a,b,t) in enumerate(captions,1)))
    return dict(src=src, plan=plan, kept=kept, captions=captions, annotations=annotations, footage=footage,
                w=w, h=h, source_size=source_size, duration=duration, fonts=fonts, graphic=graphic, timeline=timeline, blank=(images/'blank.png').resolve())

def preview(job):
    """Fast pre-encode review: build every overlay and the cover, then composite each card (and the widest
    captions) onto the real source frame, so layout and wording are fixed before the long encode."""
    ctx = build(job)
    plan, w, h, work = ctx['plan'], ctx['w'], ctx['h'], job/'work'
    shots = [((n['start']+n['end'])/2, f'note {n["title"]}') for n in plan.get('annotations', [])]
    widest = sorted(plan['captions'], key=lambda c: -ctx['fonts']['caption'].getlength(c['text']))[:3]
    widest += [c for c in sorted(plan['captions'], key=lambda c: -ctx['fonts']['caption_en'].getlength(c.get('en', '')))[:3] if c not in widest]
    shots += [((c['start']+c['end'])/2, 'widest caption') for c in widest]
    g = ctx['graphic']
    if g:
        shots += [(g['source_start']+(g['end']-g['start'])*q, f'graphic {q:.0%}') for q in (0.2, 0.45, 0.95)]
    tiles = []
    for i, (t, label) in enumerate(shots):
        still = work/f'preview-{i:03}.png'
        run(['ffmpeg', '-v', 'error', '-ss', t, '-i', ctx['footage'], '-frames:v', '1', '-y', still])
        texts = [cap_text(c) for c in plan['captions'] if c['start'] <= t < c['end']]
        notes = [n for n in plan.get('annotations', []) if n['start'] <= t < n['end']]
        with Image.open(still) as frame:
            base = frame.convert('RGBA')
            if g and 0 <= t-g['source_start'] < g['end']-g['start']:
                with Image.open(g['paths'][min(len(g['paths'])-1, int((t-g['source_start'])*30))]) as im:
                    base.alpha_composite(im.convert('RGBA'), (g['x'], g['y']))
            shot = Image.alpha_composite(base, draw_overlay(w, h, plan, ctx['fonts'], texts, notes, label))
        still.unlink()
        thumb = shot.convert('RGB').resize((960, round(960*h/w)) if w >= h else (round(960*w/h), 960), Image.LANCZOS)
        strip = Image.new('RGB', (thumb.width, thumb.height+36), '#202020')
        strip.paste(thumb, (0, 36))
        ImageDraw.Draw(strip).text((10, 8), f'{t:.2f}s (source) {label}', fill='white', font=ImageFont.truetype(FONT, 22))
        tiles.append(strip)
    with Image.open(job/'work'/'cover-small.jpg') as small:
        cover_tile = Image.new('RGB', tiles[0].size if tiles else (960, 576), '#202020')
        cover_tile.paste(small.convert('RGB'), (10, 46))
        center = job/'work'/'cover-center-3x4.jpg'
        if center.exists():
            with Image.open(center) as c:
                cover_tile.paste(c.convert('RGB'), (30+small.width, 46))
        ImageDraw.Draw(cover_tile).text((10, 8), 'cover: feed size / centre 3:4', fill='white', font=ImageFont.truetype(FONT, 22))
        tiles.append(cover_tile)
    cols = 2
    tw, th = max(t.width for t in tiles), max(t.height for t in tiles)
    sheet = Image.new('RGB', (cols*tw, ((len(tiles)+cols-1)//cols)*th), '#202020')
    for i, tile in enumerate(tiles):
        sheet.paste(tile, ((i % cols)*tw, (i//cols)*th))
    sheet.save(work/'preview-sheet.jpg', quality=88)
    one_line = sum(1 for c in plan['captions'] if len(wrap(c['text'], ctx['fonts']['caption'], w*0.83)) == 1)
    result = {'editorial_sha256': sha256_file(job/'editorial.json'), 'sheet': str((work/'preview-sheet.jpg').resolve()),
              'cover': str((job/'cover.jpg').resolve()), 'captions': len(plan['captions']),
              'one_line_captions': one_line, 'annotations': len(plan.get('annotations', []))}
    write(work/'preview-check.json', result)
    print(json.dumps(result, ensure_ascii=False))
    print('Preview ready. Look at the sheet, cover.jpg and the small covers; fix editorial.json and re-run preview '
          'until nothing changes, then render once.')
    return result

def chunk_specs(ctx):
    """Split the edited timeline into fixed-length chunks keyed by everything that affects their pixels, so a text or
    layout fix re-encodes only the chunks it touches."""
    total, step = round(ctx['duration']*30), CHUNK_SECONDS*30
    stat = ctx['footage'].stat()
    base = [str(ctx['footage'].resolve()), stat.st_size, stat.st_mtime_ns, ctx['w'], ctx['h'], ENCODE]
    digests = {}
    def digest(path):
        if path not in digests:
            digests[path] = sha256_file(path)
        return digests[path]
    g, specs = ctx['graphic'], []
    for f0 in range(0, total, step):
        f1 = min(total, f0+step)
        a, b, offset, pieces = f0/30, f1/30, 0.0, []
        for s, e in ctx['kept']:
            lo, hi = max(a, offset), min(b, offset+e-s)
            if hi-lo > 1e-6:
                pieces.append((round(s+lo-offset, 6), round(s+hi-offset, 6)))
            offset += e-s
        overlays = [(round(max(x, a)-a, 6), round(min(y, b)-a, 6), png) for x, y, png in ctx['timeline'] if x < b and y > a]
        graphic = None
        if g and g['start'] < b and g['end'] > a:
            first = max(0, round((a-g['start'])*30))
            if first < len(g['paths']):
                graphic = dict(first=first, delay=round(max(0.0, g['start']-a), 6), x=g['x'], y=g['y'], pattern=g['pattern'],
                               names=[digest(q) for q in g['paths'][first:first+f1-f0]])
        ident = [base, f1-f0, pieces, [(x, y, digest(q)) for x, y, q in overlays],
                 graphic and [graphic[k] for k in ('first', 'delay', 'x', 'y', 'names')]]
        specs.append(dict(key=hashlib.sha256(json.dumps(ident).encode()).hexdigest()[:24], frames=f1-f0,
                          pieces=pieces, overlays=overlays, graphic=graphic))
    return specs

def encode_chunk(ctx, c, store, live):
    """Cut, concat and burn in RGBA overlays for one chunk (no libass/drawtext needed); phone autorotation preserved."""
    n, inputs, filters = len(c['pieces']), [], []
    for i, (s, e) in enumerate(c['pieces']):
        # 1 ms early so a frame sitting exactly on the boundary is not skipped by the seek.
        inputs += ['-ss', f'{max(0, s-0.001):.6f}', '-t', f'{e-s:.6f}', '-i', ctx['footage']]
        filters.append(f'[{i}:v]setpts=PTS-STARTPTS,fps=30,setsar=1[v{i}]')
    filters.append(''.join(f'[v{i}]' for i in range(n))+f'concat=n={n}:v=1:a=0,tpad=stop_mode=clone:stop_duration=1[cut]')
    lines = ['ffconcat version 1.0']
    for x, y, png in c['overlays']:
        lines += [f"file '{png}'", f'duration {y-x:.6f}']
    lines.append(f"file '{ctx['blank']}'")
    (store/f"{c['key']}.ffconcat").write_text('\n'.join(lines)+'\n')
    inputs += ['-f', 'concat', '-safe', '0', '-i', store/f"{c['key']}.ffconcat"]
    under = 'cut'
    if c['graphic']:
        g = c['graphic']
        inputs += ['-framerate', '30', '-start_number', str(g['first']), '-i', g['pattern']]
        filters.append(f"[{n+1}:v]format=rgba,setpts=PTS+{g['delay']:.6f}/TB[g]")
        filters.append(f"[cut][g]overlay={g['x']}:{g['y']}:eof_action=pass:format=yuv420[base]")
        under = 'base'
    filters += [f'[{n}:v]format=rgba[s]', f'[{under}][s]overlay=eof_action=pass:format=yuv420[v]']
    script = store/f"{c['key']}.ffscript"
    script.write_text(';\n'.join(filters))
    partial = store/f"{c['key']}.partial.mp4"
    cmd = [str(x) for x in ['ffmpeg', '-v', 'error', '-nostdin', *inputs, '-filter_complex_script', script, '-map', '[v]',
           '-frames:v', c['frames'], '-r', '30', '-video_track_timescale', '15360', *ENCODE, '-y', partial]]
    child = subprocess.Popen(cmd)
    live.add(child)
    try:
        if child.wait():
            raise subprocess.CalledProcessError(child.returncode, cmd)
    finally:
        live.discard(child)
    partial.replace(store/f"{c['key']}.mp4")
    for tmp in (script, store/f"{c['key']}.ffconcat"):
        tmp.unlink()

def render(job, require_preview=True):
    require_title_approval(read(job/'editorial.json'))
    if require_preview:
        stamp = job/'work'/'preview-check.json'
        if not stamp.exists() or read(stamp).get('editorial_sha256') != sha256_file(job/'editorial.json'):
            raise ValueError('Run preview on the current editorial.json and review the sheet before the long encode')
    ctx = build(job)
    src, plan, kept, captions, footage = ctx['src'], ctx['plan'], ctx['kept'], ctx['captions'], ctx['footage']
    w, h, source_size, duration, work = ctx['w'], ctx['h'], ctx['source_size'], ctx['duration'], job/'work'
    # A new render replaces the media; invalidate the previous handoff and QA first, even if encoding later fails.
    write(job/'publish-status.json', {'xiaohongshu':{'status':'fields_pending','video_upload':'user'},
          'wechat_channels':{'status':'fields_pending','video_upload':'user'}})
    for stale in ('publish.json', 'render-check.json', 'qa-check.json'):
        (job/stale).unlink(missing_ok=True)
    chunks = chunk_specs(ctx)
    store = work/'chunks'
    store.mkdir(exist_ok=True)
    todo = [c for c in chunks if not (store/f"{c['key']}.mp4").exists()]
    print(f'{len(chunks)} chunks, {len(todo)} to encode', flush=True)
    live, pool = set(), ThreadPoolExecutor(RENDER_WORKERS)
    try:
        list(pool.map(lambda c: encode_chunk(ctx, c, store, live), todo))
    except BaseException:
        # Failure or stop signal: drop queued chunks and kill running encoders; finished chunks stay cached.
        pool.shutdown(wait=False, cancel_futures=True)
        for child in list(live):
            child.kill()
        raise
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    filters = [f'[0:a]atrim=start={a}:end={b},asetpts=PTS-STARTPTS[a{i}]' for i, (a, b) in enumerate(kept)]
    # Optional editorial `audio_filter` (e.g. fan-noise reduction) runs on the joined audio; it is part of the
    # final audio encode only, so changing it never invalidates cached video chunks.
    af = ctx['plan'].get('audio_filter')
    filters.append(''.join(f'[a{i}]' for i in range(len(kept)))+f'concat=n={len(kept)}:v=0:a=1'+('[araw];[araw]'+af if af else '')+'[a]')
    (work/'render.ffscript').write_text(';\n'.join(filters))
    (store/'list.ffconcat').write_text('ffconcat version 1.0\n'+''.join(
        f"file '{c['key']}.mp4'\nduration {c['frames']/30:.6f}\n" for c in chunks))
    output = job / 'video.mp4'
    partial = job / 'video.partial.mp4'
    run(['ffmpeg', '-v', 'error', '-i', footage, '-f', 'concat', '-safe', '0', '-i', store/'list.ffconcat',
         '-filter_complex_script', work/'render.ffscript', '-map', '1:v', '-map', '[a]', '-c:v', 'copy',
         '-c:a', 'aac', '-b:a', '160k', '-movflags', '+faststart', '-y', partial])
    expected = sum(c['frames'] for c in chunks)
    counted = int(subprocess.check_output(['ffprobe', '-v', 'error', '-select_streams', 'v', '-count_packets', '-show_entries',
                                           'stream=nb_read_packets', '-of', 'csv=p=0', str(partial)]).split()[0].strip(b','))
    if counted != expected:
        raise RuntimeError(f'Joined video has {counted} frames, expected {expected}')
    for stale in store.glob('*.mp4'):
        if stale.stem not in {c['key'] for c in chunks}:
            stale.unlink()
    output_info = probe(partial)
    output_stream = next(s for s in output_info['streams'] if s['codec_type'] == 'video')
    require_resolution(plan, source_size, (output_stream['width'], output_stream['height']), 'Rendered video')
    actual = float(output_info['format']['duration'])
    if abs(actual-duration)>0.2:
        raise RuntimeError('Rendered duration differs from edit timeline')
    partial.replace(output)
    # Independent platform cover, not a silent intro inserted into the spoken video.
    write(job / 'publish.json', {'source_sha256':src['sha256'], 'video':str(output.resolve()),
          'cover':str((job/'cover.jpg').resolve()), 'platforms':plan['platforms']})
    write(job/'render-check.json',{'expected_duration':duration,'actual_duration':actual,'caption_count':len(captions),
          'width':w,'height':h,'editorial_sha256':sha256_file(job/'editorial.json')})
    print('Rendered. Agent must visually inspect caption frames and cover, decode-check video, then publish.')

def check(job):
    """Deterministic QA and a compact visual review, without external services."""
    manifest, src, plan = read(job/'publish.json'), read(job/'source.json'), read(job/'editorial.json')
    rendered = read(job/'render-check.json').get('editorial_sha256')
    if rendered and rendered != sha256_file(job/'editorial.json'):
        raise ValueError('editorial.json changed after the last render; run render again before check')
    video = Path(manifest['video'])
    info = probe(video)
    source_size = frame_size(Path(src['path']), job/'work')
    output_size = frame_size(video, job/'work')
    require_resolution(plan, source_size, output_size, 'Delivery video')
    duration = float(info['format']['duration'])
    cuts = plan.get('cuts', [])
    kept = keep_ranges(src['duration'], cuts)
    if abs(duration-sum(b-a for a,b in kept)) > 0.2:
        raise ValueError('Rendered duration differs from edit timeline')
    if not any(s['codec_type']=='audio' for s in info['streams']):
        raise ValueError('Final video has no audio stream')
    run(['ffmpeg','-v','error','-i',video,'-f','null','-'])
    marks = [(0.5,'start'),(duration/2,'middle'),(max(0,duration-1),'end')]
    marks += [((mapped(n['start'],kept)+mapped(n['end'],kept))/2,f'note {n["title"]}') for n in plan.get('annotations',[])]
    if plan.get('graphic'):
        a, b = (mapped(plan['graphic'][k],kept) for k in ('start','end'))
        marks += [(a+(b-a)*q,f'graphic {q:.0%}') for q in (0.05,0.3,0.6,0.95)]+[(a-0.1,'before graphic'),(b+0.1,'after graphic')]
    for i,(a,b) in enumerate(sorted(cuts),1):
        t = mapped(a,kept) if a > 0 else 0
        marks += [(t-0.15,f'cut{i} before'),(t+0.15,f'cut{i} after')]
    labels = {}
    for t,label in marks:
        t = round(max(0,min(duration-0.15,t)),3)
        labels[t] = labels[t]+' / '+label if t in labels else label
    points = sorted(labels)
    thumbs = []
    for i,t in enumerate(points):
        path = job/'work'/f'qa-{i:03}.jpg'
        run(['ffmpeg','-v','error','-ss',t,'-i',video,'-frames:v','1','-vf','scale=360:-2:out_range=full,format=yuvj420p','-y',path])
        with Image.open(path) as frame:
            thumb = frame.convert('RGB').copy()
        strip = Image.new('RGB',(thumb.width,thumb.height+30),'#202020')
        strip.paste(thumb,(0,30))
        ImageDraw.Draw(strip).text((8,8),f'{t:.3f}s {labels[t]}',fill='white',font=ImageFont.truetype(FONT,16))
        thumbs.append(strip)
    cols = min(3,len(thumbs)); tw,th = thumbs[0].size
    sheet = Image.new('RGB',(cols*tw,((len(thumbs)+cols-1)//cols)*th),'#202020')
    for i,thumb in enumerate(thumbs): sheet.paste(thumb,((i%cols)*tw,(i//cols)*th))
    sheet.save(job/'work/qa-contact-sheet.jpg',quality=90)
    result = {'full_decode_passed':True,'duration':duration,'caption_count':len(plan['captions']),
              'source_resolution':source_size,'output_resolution':output_size,
              'cuts':cuts,'review_times':points,'video_sha256':sha256_file(video),
              'contact_sheet':str((job/'work/qa-contact-sheet.jpg').resolve()),'cover':manifest['cover'],
              'visual_review':'required','audio_listening':'not_verified'}
    write(job/'qa-check.json',result)
    print(json.dumps(result,ensure_ascii=False))
    return result

def cover(job, frame=None, time=None):
    """Rebuild only cover.jpg (video untouched); overrides leave editorial.json unchanged so check stays valid."""
    plan = read(job/'editorial.json')
    require_title_approval(plan)
    if frame is not None:
        plan['cover_frame'] = frame
    if time is not None:
        plan['cover_time'], plan['cover_frame'] = time, None
    make_cover(read(job/'source.json'), plan, job)
    print(f'Cover written: {job/"cover.jpg"}; review it, work/cover-small.jpg and (landscape) work/cover-center-3x4.jpg, then update cover hash/upload records.')

def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest='action',required=True)
    p = sub.add_parser('prepare'); p.add_argument('source',type=Path); p.add_argument('job',type=Path)
    p.add_argument('--allow-long',action='store_true',help='user-approved input longer than 15.5 minutes')
    p = sub.add_parser('captions'); p.add_argument('job',type=Path)
    p = sub.add_parser('preview'); p.add_argument('job',type=Path)
    p = sub.add_parser('render'); p.add_argument('job',type=Path)
    p = sub.add_parser('check'); p.add_argument('job',type=Path)
    p = sub.add_parser('cover'); p.add_argument('job',type=Path)
    p.add_argument('--frame',help='still inside the job, e.g. work/native-8.png; overrides cover_frame')
    p.add_argument('--time',type=float,help='source seconds; overrides cover_time')
    args = parser.parse_args()
    if args.action=='prepare': prepare(args.source,args.job.resolve(),args.allow_long)
    elif args.action=='captions': draft_captions(args.job.resolve())
    elif args.action=='preview': preview(args.job.resolve())
    elif args.action=='render': render(args.job.resolve())
    elif args.action=='cover': cover(args.job.resolve(),args.frame,args.time)
    else: check(args.job.resolve())

def _stop(signum, _frame):
    # subprocess.run kills its child when the wait is interrupted, so a stopped job leaves no orphan ffmpeg.
    raise KeyboardInterrupt(f'signal {signum}')

if __name__ == '__main__':
    import signal
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, _stop)
    try:
        main()
    except (ValueError, RuntimeError) as error:
        print(f'Cannot complete: {error}', file=sys.stderr)
        sys.exit(1)
    except subprocess.CalledProcessError as error:
        print(f'Cannot complete: external command failed ({error.returncode}): {" ".join(error.cmd[:3])} ...', file=sys.stderr)
        sys.exit(1)
