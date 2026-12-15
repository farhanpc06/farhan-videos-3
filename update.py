"""Looks for new videos in the portfolio's Drive folder, makes web versions and adds them to new.json.

The website reads new.json, so nothing else has to change. The folder id comes from the DRIVE_FOLDER
secret, and files are remembered by a hash, so no Drive links are published here.
"""
import datetime, hashlib, html, json, os, re, shutil, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path

HERE = Path(__file__).parent
FIRST = 100              # files here are numbered 100 to 199
FILE_LIMIT = 95e6        # GitHub refuses files over 100 MB
SPACE_LIMIT = 930e6      # a GitHub Pages site may hold 1 GB
PER_RUN = 6
VIDEO = {'.mp4', '.mov', '.m4v', '.mkv', '.webm', '.avi'}
# A folder belongs to the first category whose word is in its name
FOLDERS = [('hyper', 'hypermarket'), ('food', 'food'), ('hospitality', 'hospitality-events'), ('event', 'hospitality-events'),
           ('lifestyle', 'lifestyle'), ('motion', 'motion'), ('editorial', 'my-editorial'), ('opening', 'openings'), ('ai ', 'ai-content')]


def key(file_id): return hashlib.sha256(file_id.encode()).hexdigest()[:16]
def category(name): return next((c for w, c in FOLDERS if w in name.lower() + ' '), None)


def retry(job, times=4):
    for i in range(times):
        try: return job()
        except Exception:
            if i == times - 1: raise
            time.sleep(5 * 2 ** i)


def listing(folder):
    def job():
        with urllib.request.urlopen('https://drive.google.com/embeddedfolderview?id=' + folder, timeout=60) as r: page = r.read().decode()
        if 'flip-entries' not in page and 'flip-entry' not in page: raise RuntimeError('Drive did not show the folder. Is it still shared by link?')
        return [(m[1], 'folder' if '/folders/' in m[2] else 'video' if '/type/video/' in m[0] else 'other', html.unescape(m[3])) for m in
                re.finditer(r'id="entry-([^"]+)".*?<a href="([^"]+)".*?flip-entry-title">(.*?)</div>', page, re.S)]
    return retry(job)


def drive_videos(root):
    found, tops = [], [e for e in listing(root) if e[1] == 'folder']
    if not tops: raise RuntimeError('No category folders found in Drive. Is the folder still shared by link?')
    def walk(folder, cat):
        for i, kind, name in listing(folder):
            if kind == 'folder': walk(i, cat)
            elif kind == 'video' or Path(name).suffix.lower() in VIDEO: found.append((i, cat, name))
    for i, _, name in tops: walk(i, category(name))     # no match gives None, and main() reports those videos
    found += [(i, None, name) for i, kind, name in listing(root) if kind == 'video']
    return found


def names(filename):
    """'Client - Title.mp4' gives both; 'Title.mp4' gives only a title."""
    stem = filename[:-len(Path(filename).suffix)] if Path(filename).suffix.lower() in VIDEO else filename
    s = re.sub(r'\s+', ' ', re.sub(r'[_<>"`]+', ' ', stem)).strip()
    client, dash, title = s.partition(' - ')
    return (title.strip()[:70], client.strip()[:40]) if dash and title.strip() and client.strip() else (s[:70] or 'New video', '')


def ff(*a):
    r = subprocess.run(['ffmpeg', '-hide_banner', '-v', 'error', '-y', *map(str, a)], capture_output=True)
    if r.returncode: raise RuntimeError('ffmpeg: ' + r.stderr.decode(errors='replace')[-400:])
    return r.stdout


def probe(p):
    d = json.loads(subprocess.run(['ffprobe', '-v', 'error', '-show_streams', '-show_format', '-of', 'json', str(p)], capture_output=True, check=True).stdout)
    v = next(x for x in d['streams'] if x['codec_type'] == 'video' and not x.get('disposition', {}).get('attached_pic'))
    return v, float(d['format']['duration'])


def download(file_id, to):
    def job():
        with urllib.request.urlopen(f'https://drive.usercontent.google.com/download?id={file_id}&export=download&confirm=t', timeout=180) as r:
            if 'text/html' in r.headers.get('Content-Type', ''): raise RuntimeError('Drive sent a web page instead of the video')
            size = int(r.headers.get('Content-Length') or 0)
            with open(to, 'wb') as f: shutil.copyfileobj(r, f, 1 << 20)
        if size and to.stat().st_size != size: raise RuntimeError('The download stopped early')
    retry(job)


def best_moment(p, length):
    """A sharp, well-lit frame from the first part of the film, for the cover and preview."""
    import numpy as np
    best = (-1, length * .3)
    for i in range(16):
        t = length * (.06 + .66 * i / 15)
        raw = ff('-ss', f'{t:.2f}', '-i', p, '-frames:v', 1, '-vf', 'scale=160:160,format=gray', '-f', 'rawvideo', '-')
        if len(raw) != 25600: continue
        g = np.frombuffer(raw, np.uint8).reshape(160, 160).astype(float)
        light = g.mean() / 255
        detail = np.abs(np.diff(g, axis=0)).mean() + np.abs(np.diff(g, axis=1)).mean()
        score = min(detail, 22) * min(g.std(), 60) * max(.05, 1 - abs(light - .45) * 1.6)
        if score > best[0]: best = (score, t)
    return best[1]


def make(src, n, out):
    v, length = probe(src)
    side = 1080 if length < 480 else 720     # very long films only fit as 720p
    up, down = map(int, v['avg_frame_rate'].split('/'))
    f = []
    if v.get('color_transfer') in ('arib-std-b67', 'smpte2084'):   # phone HDR to normal colour
        f += ['zscale=t=linear:npl=203', 'format=gbrpf32le', 'zscale=p=bt709', 'tonemap=hable:desat=0', 'zscale=t=bt709:m=bt709:r=tv']
    # never larger than 1080 on the short side, never enlarged, always even
    f += ["scale='if(gt(iw,ih),-2,min(%d,trunc(iw/2)*2))':'if(gt(iw,ih),min(%d,trunc(ih/2)*2),-2)':flags=lanczos+accurate_rnd" % (side, side)]
    if down and up / down > 31: f += ['fps=30']
    f = ','.join(f + ['setsar=1', 'format=yuv420p'])
    film = out / f'{n}.mp4'
    common = ['-i', src, '-map', '0:v:0', '-map', '0:a:0?', '-vf', f, '-c:v', 'libx264', '-preset', 'slower', '-profile:v', 'high', '-g', 120]
    tail = ['-c:a', 'aac', '-b:a', '192k', '-ac', 2, '-movflags', '+faststart', '-map_metadata', '-1', film]
    ff(*common, '-crf', 18, *tail)
    if film.stat().st_size > FILE_LIMIT:
        rate = int(FILE_LIMIT * .97 * 8 / length - 192000)
        if rate < 450000: raise RuntimeError('This film is too long for the website. Keep it under about 19 minutes.')
        log, video = out / 'pass', common[:2] + ['-map', '0:v:0'] + common[6:]
        ff(*video, '-b:v', rate, '-maxrate', rate * 3, '-bufsize', rate * 6, '-passlogfile', log, '-pass', 1, '-an', '-f', 'null', os.devnull)
        ff(*common, '-b:v', rate, '-maxrate', rate * 3, '-bufsize', rate * 6, '-passlogfile', log, '-pass', 2, *tail)
        for x in out.glob('pass*'): x.unlink()
    if film.stat().st_size > 99e6: raise RuntimeError('The web version came out over 99 MB')
    v, length = probe(film)
    w, h = v['width'], v['height']
    small = 'scale=-2:540:flags=lanczos' if w > h else 'scale=540:-2:flags=lanczos'
    at = best_moment(film, length)
    ff('-ss', f'{at:.2f}', '-i', film, '-frames:v', 1, '-vf', small, '-q:v', 3, out / f'{n}.jpg')
    ff('-ss', f'{max(0, min(at - .6, length - 4.6)):.2f}', '-t', 4.5, '-i', film, '-an', '-vf', small + ',unsharp=3:3:0.35,fps=30,format=yuv420p', '-c:v', 'libx264',
       '-preset', 'slow', '-crf', 23, '-maxrate', '1500k', '-bufsize', '3000k', '-movflags', '+faststart', '-map_metadata', '-1', out / f'{n}p.mp4')
    return dict(s=round(length), ar=round(w / h, 4))


def main():
    data = json.loads((HERE / 'new.json').read_text('utf8'))
    known = set(json.loads((HERE / 'known.json').read_text('utf8')))
    drive = drive_videos(os.environ['DRIVE_FOLDER'].strip())
    mine = {v['key']: v for v in data['videos']}
    changed = False
    for i, cat, name in drive:             # renamed or moved in Drive: follow it
        v = mine.get(key(i))
        if v and cat and (v['t'], v['by'], v['cat']) != (*names(name), cat): v['t'], v['by'] = names(name); v['cat'] = cat; changed = True
    fresh = [d for d in drive if key(d[0]) not in known and key(d[0]) not in mine]
    print(f'{len(drive)} videos in Drive, {len(fresh)} new')
    if '--check' in sys.argv:
        with open(os.environ.get('GITHUB_OUTPUT', os.devnull), 'a') as f: f.write(f'new={len(fresh)}\n')
    else:
        problems, added = [], 0
        for i, cat, name in sorted(fresh, key=lambda d: not d[1]):
            if added == PER_RUN: print('The rest will be added in the next check'); break
            n = max([FIRST - 1, data.get('last', 0)] + [v['n'] for v in data['videos']]) + 1
            try:
                if not cat: raise RuntimeError('It is not inside one of the 8 category folders, so move it into one.')
                with tempfile.TemporaryDirectory() as t:
                    t = Path(t); src = t / 'source'; out = t / 'out'; out.mkdir()
                    download(i, src); info = make(src, n, out)
                    used, more = (sum(x.stat().st_size for x in d.iterdir() if x.is_file()) for d in (HERE, out))
                    if used + more > SPACE_LIMIT or n > 199: raise RuntimeError('This video space is full. A new one (farhan-videos-4) is needed.')
                    for x in out.iterdir(): shutil.move(str(x), HERE / x.name)
                title, client = names(name)
                data['videos'].insert(0, dict(n=n, cat=cat, t=title, by=client, **info, key=key(i), added=str(datetime.date.today())))
                data['last'] = n; changed = True; added += 1
                print(f'Added {n}: {title} ({cat}, {info["s"]} s)')
            except Exception as e:
                problems.append(f'{name}: {e}'); print(f'::error::{name}: {e}')
        # every problem is tried again at each check, but only emailed once
        told = data.get('problems', [])
        if problems != told: data['problems'] = problems; changed = True
        news = [p for p in problems if p not in told]
        (HERE / 'problems.txt').write_text('\n'.join(news), 'utf8') if news else (HERE / 'problems.txt').unlink(missing_ok=True)
        done = known | {v['key'] for v in data['videos']}
        print(f'{sum(key(d[0]) in done for d in drive)} of {len(drive)} Drive videos are on the website')
    if changed: (HERE / 'new.json').write_text(json.dumps(data, ensure_ascii=False, indent=1) + '\n', 'utf8')


if __name__ == '__main__': main()
