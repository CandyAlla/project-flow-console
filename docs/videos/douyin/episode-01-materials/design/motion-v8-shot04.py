#!/usr/bin/env python3
"""Emphasize existing source pixels in shot 04; never render a full episode.

Usage: python3 design/motion-v8-shot04.py --preview
       python3 design/motion-v8-shot04.py

The source's burned captions and all pixels outside the product area are kept
in place. No product UI is drawn, no states or text are added, and no audio is
encoded. The PNG assets generated here are only transparent accent outlines.
"""
from pathlib import Path
import argparse
import hashlib
import json
import math
import struct
import subprocess
import zlib

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / 'audio/4431D51E-B491-4F59-8C5D-15F08B96068D/4431D51E-B491-4F59-8C5D-15F08B96068D.mp4'
OUT = ROOT / 'video/motion-v8/shot-04-motion.mp4'
STILLS = ROOT / 'stills/motion-v8'
ASSETS = STILLS / 'shot04-assets'
START, END, FPS = 544, 886, 30
ZOOM_START, ZOOM_RISE, ZOOM_HOLD, ZOOM_END = 233/30, 253/30, 306/30, 332/30


def png(path, width, height, pixel):
    """Small stdlib RGBA writer: no image-generation dependency."""
    data = bytearray()
    for y in range(height):
        data.append(0)
        for x in range(width):
            data.extend(pixel(x, y))
    def chunk(name, payload):
        return struct.pack('!I', len(payload)) + name + payload + struct.pack('!I', zlib.crc32(name + payload) & 0xffffffff)
    path.write_bytes(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('!2I5B', width, height, 8, 6, 0, 0, 0)) + chunk(b'IDAT', zlib.compress(data, 6)) + chunk(b'IEND', b''))


def outline(path, width, height, radius):
    # A 2 px stroke with a low-opacity soft edge. Only accent pixels are added.
    def pixel(x, y):
        qx = abs(x - (width - 1)/2) - (width/2 - 8 - radius)
        qy = abs(y - (height - 1)/2) - (height/2 - 8 - radius)
        d = math.hypot(max(qx, 0), max(qy, 0)) + min(max(qx, qy), 0) - radius
        alpha = max(.43 * max(0, 1.7 - abs(d)), .09 * math.exp(-d*d/18))
        return 62, 93, 180, round(255 * min(alpha, .60))
    png(path, width, height, pixel)


def graph(preview):
    z = f"(1+0.06*if(lt(t,{ZOOM_START}),0,if(lt(t,{ZOOM_RISE}),(1-cos(PI*(t-{ZOOM_START})/({ZOOM_RISE}-{ZOOM_START})))/2,if(lt(t,{ZOOM_HOLD}),1,if(lt(t,{ZOOM_END}),(1+cos(PI*(t-{ZOOM_HOLD})/({ZOOM_END}-{ZOOM_HOLD})))/2,0)))))"
    lines = [
        f'[0:v]trim=start_frame={START}:end_frame={END},setpts=PTS-STARTPTS,setsar=1,split[base][row]',
        "[1:v]format=rgba,fade=t=in:st=1.533333333:d=0.1:alpha=1,fade=t=out:st=1.8:d=0.4:alpha=1[card]",
        "[base][card]overlay=x=94:y=640:enable='between(t,1.533333333,2.2)':eof_action=pass[b1]",
        "[2:v]format=rgba,fade=t=in:st=6.333333333:d=0.1:alpha=1,fade=t=out:st=6.633333333:d=0.4:alpha=1[node]",
        "[b1][node]overlay=x=162:y=1046:enable='between(t,6.333333333,7.033333333)':eof_action=pass[b2]",
        f"color=c=white@0.10:s=692x340:r=30:d=11.4,format=rgba,fade=t=in:st={ZOOM_START}:d={ZOOM_RISE-ZOOM_START}:alpha=1,fade=t=out:st={ZOOM_HOLD}:d={ZOOM_END-ZOOM_HOLD}:alpha=1[upper]",
        f"[b2][upper]overlay=x=170:y=708:enable='between(t,{ZOOM_START},{ZOOM_END})':eof_action=pass[b3]",
        f"color=c=white@0.10:s=692x160:r=30:d=11.4,format=rgba,fade=t=in:st={ZOOM_START}:d={ZOOM_RISE-ZOOM_START}:alpha=1,fade=t=out:st={ZOOM_HOLD}:d={ZOOM_END-ZOOM_HOLD}:alpha=1[lower]",
        f"[b3][lower]overlay=x=170:y=1238:enable='between(t,{ZOOM_START},{ZOOM_END})':eof_action=pass[b4]",
        f"[row]crop=692:172:170:1054,scale=w='2*round(692*{z}/2)':h='2*round(172*{z}/2)':eval=frame:flags=lanczos[zoom]",
        f"[b4][zoom]overlay=x='516-overlay_w/2':y='1140-overlay_h/2':enable='between(t,{ZOOM_START},{ZOOM_END})':eof_action=pass[final]",
    ]
    if preview:
        lines.append("[final]select='eq(n,52)+eq(n,196)+eq(n,260)+eq(n,329)',format=rgb24[out]")
    else:
        lines.append('[final]format=yuv420p[out]')
    return ';\n'.join(lines)


def run(preview):
    STILLS.mkdir(parents=True, exist_ok=True)
    ASSETS.mkdir(parents=True, exist_ok=True)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    card, node = ASSETS/'task-outline.png', ASSETS/'node-outline.png'
    outline(card, 844, 436, 26)
    outline(node, 708, 188, 30)
    filters = ASSETS / ('preview-filters.txt' if preview else 'render-filters.txt')
    filters.write_text(graph(preview))
    command = ['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y', '-i', str(SOURCE), '-loop', '1', '-framerate', str(FPS), '-i', str(card), '-loop', '1', '-framerate', str(FPS), '-i', str(node), '-filter_complex_threads', '2', '-filter_complex_script', str(filters), '-map', '[out]', '-an']
    if preview:
        command += ['-fps_mode', 'vfr', '-frames:v', '4', str(STILLS/'shot-04-motion-preview-%02d.png')]
    else:
        command += ['-frames:v', str(END-START), '-r', str(FPS), '-c:v', 'libx264', '-preset', 'fast', '-crf', '18', '-threads', '3', '-pix_fmt', 'yuv420p', '-movflags', '+faststart', str(OUT)]
    subprocess.run(command, check=True)
    report = dict(source=str(SOURCE.relative_to(ROOT)), source_sha256=hashlib.sha256(SOURCE.read_bytes()).hexdigest(), output=str(OUT.relative_to(ROOT)), source_start_frame=START, source_end_frame_exclusive=END, frames=END-START, duration=11.4, fps=FPS, audio=False, scope='Internal fourth-shot video only; source pixels and burned captions. No full episode render or UI state changes.', events=[dict(global_seconds=[19.666667,20.333333], effect='Blue outline pulse around existing selected task'), dict(global_seconds=[24.466667,25.166667], effect='Soft blue outline pulse around existing current execution row'), dict(global_seconds=[25.9,29.2], effect='Existing execution row gently scales to 1.06 and returns; adjacent node contrast reduced by at most 10%; task name, title, demo badge and captions stay fixed')], preview_frames=[dict(filename=f'shot-04-motion-preview-{i+1:02d}.png',source_frame=START+n,global_seconds=(START+n)/FPS) for i,n in enumerate([52,196,260,329])])
    (ASSETS/'render-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2)+'\n')
    print(json.dumps({'preview':preview, 'output':str(STILLS if preview else OUT)},ensure_ascii=False))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--preview', action='store_true')
    run(parser.parse_args().preview)
