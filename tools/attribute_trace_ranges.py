"""Resolve bounded range samples using exact APK offsets, ELF load segments and LLVM symbols."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import zipfile


def elf_metadata(data):
    if data[:6] != b'\x7fELF\x02\x01':
        raise ValueError('Only ELF64 little-endian images are supported')
    offset, = struct.unpack_from('<Q', data, 32)
    entry_size, count = struct.unpack_from('<HH', data, 54)
    if entry_size < 56 or offset + entry_size * count > len(data):
        raise ValueError('Invalid ELF program-header table')
    loads = []
    build_id = None
    for index in range(count):
        kind, flags, start, va, _, size, _, _ = struct.unpack_from('<IIQQQQQQ', data, offset + index * entry_size)
        if kind == 1: loads.append((start, va, size))
        if kind == 4:
            p, end = start, min(start + size, len(data))
            while p + 12 <= end:
                names, descriptor, note_type = struct.unpack_from('<III', data, p)
                name_start = p + 12
                value_start = name_start + (names + 3) // 4 * 4
                next_note = value_start + (descriptor + 3) // 4 * 4
                if next_note > end: break
                if data[name_start:name_start + names].rstrip(b'\0') == b'GNU' and note_type == 3:
                    build_id = data[value_start:value_start + descriptor].hex()
                p = next_note
    return {'loads': loads, 'build_id': build_id}


def file_offset_to_va(metadata, offset):
    for start, va, size in metadata['loads']:
        if start <= offset < start + size: return va + offset - start
    raise ValueError('Mapping address is outside file-backed ELF load segments')


def summaries(document):
    if 'cases' in document:
        return [(item['mode'], item.get('main', {}).get('trace', {}).get('summary') or item['summary'])
                for item in document['cases'] if item.get('summary')]
    trace = document.get('summary', {}).get('trace')
    return [('target', trace['summary'])] if trace else []


def attribute(input_path, host_apk, engine_elf, libc_elf, addr2line):
    document = json.loads(input_path.read_text(encoding='utf-8'))
    engine_data = engine_elf.read_bytes()
    engine_meta = elf_metadata(engine_data)
    images = []
    with zipfile.ZipFile(host_apk) as archive, host_apk.open('rb') as raw:
        for item in archive.infolist():
            if not item.filename.startswith('lib/arm64-v8a/') or not item.filename.endswith('.so'): continue
            if item.compress_type != zipfile.ZIP_STORED: continue
            raw.seek(item.header_offset + 26)
            name_size, extra_size = struct.unpack('<HH', raw.read(4))
            image = archive.read(item)
            metadata = elf_metadata(image)
            start = item.header_offset + 30 + name_size + extra_size
            symbol_file = None
            if item.filename.endswith('/libengine_instrumentation.so'):
                if not metadata['build_id'] or metadata['build_id'] != engine_meta['build_id']:
                    raise ValueError('Engine Build ID differs from the mapped APK image')
                symbol_file = engine_elf
            images.append({'name': item.filename, 'start': start, 'size': item.file_size,
                           'metadata': metadata, 'symbols': symbol_file})
    libc_meta = elf_metadata(libc_elf.read_bytes()) if libc_elf else None
    reports = []
    for label, summary in summaries(document):
        diagnostics = summary['outside_diagnostics']
        rows = []
        pending = {}
        for sample in diagnostics['samples']:
            row = dict(sample)
            index = sample['mapping']
            if index < 0:
                row.update(category='unmapped', image=None)
                rows.append(row)
                continue
            mapping = diagnostics['mappings'][index]
            row['mapping_details'] = mapping
            absolute_offset = int(mapping['file_offset'], 16) + int(sample['start'], 16) - int(mapping['base'], 16)
            file = mapping['file']
            local_symbols = None
            va = None
            if '/top.niunaijun.blackbox-' in file and file.endswith('/base.apk'):
                image = next((item for item in images if item['start'] <= absolute_offset < item['start'] + item['size']), None)
                if image is None: raise ValueError('APK mapping does not match a stored native image')
                va = file_offset_to_va(image['metadata'], absolute_offset - image['start'])
                row.update(category='engine_image', image=image['name'], build_id=image['metadata']['build_id'])
                local_symbols = image['symbols']
            elif file.endswith('/bionic/libc.so') and libc_meta:
                va = file_offset_to_va(libc_meta, absolute_offset)
                row.update(category='libc', image=file, build_id=libc_meta['build_id'])
                local_symbols = libc_elf
            elif not file or file.startswith('[anon:'):
                row.update(category='anonymous_executable', image=file or None)
            else:
                row.update(category='other_file', image=file)
            if va is not None: row['elf_address'] = hex(va)
            rows.append(row)
            if local_symbols:
                pending.setdefault(str(local_symbols), []).append((len(rows) - 1, va))
        for image, addresses in pending.items():
            command = [str(addr2line), '-f', '-C', '-e', image, *[hex(address) for _, address in addresses]]
            lines = subprocess.check_output(command, text=True, encoding='utf-8').splitlines()
            if len(lines) != 2 * len(addresses): raise ValueError('Unexpected LLVM symbolization result')
            for position, (index, _) in enumerate(addresses):
                rows[index]['function'] = lines[position * 2]
                rows[index]['source_location'] = lines[position * 2 + 1]
        counts = Counter()
        functions = Counter()
        for row in rows:
            counts[row['category']] += row['hits']
            if row.get('function'): functions[row['function']] += row['hits']
        accounted = sum(counts.values()) + diagnostics['overflow_events']
        reports.append({'label': label, 'target_blocks': summary['target_blocks'],
                        'outside_blocks': summary['outside_blocks'], 'phases': diagnostics['phases'],
                        'category_counts': dict(counts), 'function_counts': dict(functions),
                        'overflow_events': diagnostics['overflow_events'],
                        'all_events_accounted': accounted == summary['outside_blocks'],
                        'samples': rows})
    return {'input': str(input_path), 'engine_build_id': engine_meta['build_id'],
            'host_apk_sha256': hashlib.sha256(host_apk.read_bytes()).hexdigest(), 'reports': reports,
            'scope': 'Only code addresses and mapping metadata are resolved. Anonymous ranges remain classified by mapping unless independently identified.'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, required=True)
    parser.add_argument('--host-apk', type=Path, default=Path('artifacts/NewBlackbox-P6-arm64-debug.apk'))
    parser.add_argument('--engine-elf', type=Path, default=Path('artifacts/instrumentation-arm64/libengine_instrumentation.so'))
    parser.add_argument('--libc-elf', type=Path)
    parser.add_argument('--addr2line', type=Path, default=Path('D:/platform/Android/Sdk/ndk/25.2.9519653/toolchains/llvm/prebuilt/windows-x86_64/bin/llvm-addr2line.exe'))
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = attribute(args.input, args.host_apk, args.engine_elf, args.libc_elf, args.addr2line)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps([{key: value for key, value in item.items() if key != 'samples'} for item in result['reports']], indent=2))
