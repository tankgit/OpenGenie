"""Portable debug snapshots. This isolated helper uses only the bundled stdlib.

The native app passes bytes over pipes. Never extract or execute an archive entry.
Each reference is bound to a row/clip index, not to a user-supplied filename.
"""
import base64
import io
import json
import stat
import sys
import wave
import zipfile

MAX_BYTES = 160 * 1024 * 1024
MAX_ROWS = 32000
MAX_AUDIO = 2048
MAX_IMAGE = 4 * 1024 * 1024
MAX_WAV = 8 * 1024 * 1024
SCHEMA = 'opengenie.debug-archive'
IMAGES = {'image/jpeg': 'jpg', 'image/png': 'png', 'image/webp': 'webp'}


def require(condition, message='调试包格式无效或内容已损坏'):
    if not condition:
        raise ValueError(message)


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode()


def validate(log):
    require(isinstance(log, dict) and log.get('schema') == 'opengenie.debug-log'
            and log.get('version') in (1, 2), '不支持的调试日志版本')
    rows, audio = log.get('rows'), log.get('audio', [])
    require(isinstance(rows, list) and isinstance(audio, list))
    require(len(rows) <= MAX_ROWS and len(audio) <= MAX_AUDIO, '调试包中的事件或音频数量超过限制')
    for items, key in ((rows, 'title'), (audio, 'label')):
        require(all(isinstance(item, dict) and isinstance(item.get('lane'), str)
                    and isinstance(item.get(key), str) for item in items))
    return log


def assets(log):
    for i, row in enumerate(log['rows']):
        for suffix, owner in (('', row), ('-data', row.get('data'))):
            media = owner.get('media') if isinstance(owner, dict) else None
            if not isinstance(media, dict) or not media.get('b64'):
                continue
            ext = IMAGES.get(media.get('mime') or 'image/jpeg')
            if ext:
                yield media, 'b64', f'images/{i:06d}{suffix}.{ext}', MAX_IMAGE
    for i, clip in enumerate(log.get('audio', [])):
        if clip.get('pcm'):
            yield clip, 'pcm', f'audio/{i:06d}.wav', MAX_WAV


def wav_bytes(clip, pcm):
    channels, rate = clip.get('channels', 1), clip.get('sampleRate', 16000)
    require(clip.get('encoding', 'pcm_s16le') == 'pcm_s16le' and type(channels) is int
            and 1 <= channels <= 32 and type(rate) is int and 1 <= rate <= 384000
            and len(pcm) % (2 * channels) == 0, '不支持的音频格式')
    out = io.BytesIO()
    with wave.open(out, 'wb') as stream:
        stream.setparams((channels, 2, rate, 0, 'NONE', ''))
        stream.writeframes(pcm)
    return out.getvalue()


def pack(raw):
    require(len(raw) <= MAX_BYTES, '日志过大')
    log = validate(json.loads(raw))
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=4) as archive:
        for owner, key, name, limit in assets(log):
            require(isinstance(owner[key], str))
            data = base64.b64decode(owner[key], validate=True)
            if key == 'pcm':
                data = wav_bytes(owner, data)
            require(0 < len(data) <= limit, '单个媒体文件大小超出限制')
            archive.writestr(name, data)
            owner[key] = {'file': name}
        archive.writestr('manifest.json', encode({'schema': SCHEMA, 'version': 1, 'log': log}))
    require(out.tell() <= MAX_BYTES, '压缩包过大')
    return out.getvalue()


def unpack(raw):
    require(len(raw) <= MAX_BYTES, '压缩包过大')
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        entries = archive.infolist()
        require(len(entries) <= MAX_ROWS * 2 + MAX_AUDIO + 1)
        remaining = {entry.filename for entry in entries}
        require(len(remaining) == len(entries), '压缩包中有重名文件')
        require(sum(entry.file_size for entry in entries) <= MAX_BYTES, '压缩包解压后过大')
        for entry in entries:
            require(entry.filename == entry.orig_filename and not entry.flag_bits & 1
                    and entry.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                    and stat.S_IFMT(entry.external_attr >> 16) in (0, stat.S_IFREG))

        def read(name, limit):
            require(name in remaining, '调试包缺少清单或媒体文件')
            remaining.remove(name)
            info = archive.getinfo(name)
            require(0 < info.file_size <= limit, '调试包中的文件大小异常')
            data = archive.read(info)  # also checks the ZIP CRC
            require(len(data) == info.file_size)
            return data

        manifest = json.loads(read('manifest.json', MAX_BYTES))
        require(isinstance(manifest, dict) and manifest.get('schema') == SCHEMA and manifest.get('version') == 1,
                '不支持的调试包版本')
        log = validate(manifest.get('log'))
        for owner, key, name, limit in assets(log):
            require(owner[key] == {'file': name}, '调试包中的媒体引用与事件不匹配')
            data = read(name, limit)
            if key == 'pcm':
                # Accept exactly the PCM WAV layout we write. Check the header,
                # channel count, rate and declared lengths against the log.
                require(len(data) > 44 and wav_bytes(owner, data[44:]) == data, '音频与日志不匹配')
                data = data[44:]
            owner[key] = base64.b64encode(data).decode('ascii')
        require(not remaining, '压缩包包含未引用的文件')
        result = encode(log)
        require(len(result) <= MAX_BYTES, '还原的日志过大')
        return result


if __name__ == '__main__':
    try:
        convert = {'pack': pack, 'unpack': unpack}[sys.argv[1]]
        sys.stdout.buffer.write(convert(sys.stdin.buffer.read(MAX_BYTES + 1)))
    except Exception:
        # Keep traces, media and paths out of console logs.
        sys.exit(1)
