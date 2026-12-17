"""
검사용 OLE 복합 파일을 만든다. 실제 문서를 저장소에 두지 않고 HWP 구조를 합성하기 위한 도구다.

4096 bytes보다 작은 스트림은 규격상 따로 저장해야 하므로, 모든 스트림을 0으로 4096 bytes까지 채운다.
HWP의 압축 스트림과 고정 크기 머리 정보는 뒤에 붙은 0을 무시한다.
"""

import struct

SECTOR_SIZE = 512
MIN_STREAM_SIZE = 4096
FREE = 0xFFFFFFFF
END_OF_CHAIN = 0xFFFFFFFE
FAT_SECTOR = 0xFFFFFFFD
STORAGE, STREAM, ROOT = 1, 2, 5


def directory_entry(
    name: str, kind: int, right: int = FREE, child: int = FREE, start: int = 0, size: int = 0
) -> bytes:
    """
    128 bytes 디렉터리 항목 하나를 만든다.

    :param name: 스트림이나 저장소 이름.
    :param kind: STORAGE, STREAM, ROOT 중 하나.
    :param right: 같은 저장소의 다음 항목 번호.
    :param child: 저장소 안의 첫 항목 번호.
    :param start: 첫 섹터 번호.
    :param size: 스트림 크기.
    :return: 디렉터리 항목.
    """

    encoded = name.encode("utf-16-le") + b"\x00\x00"
    return (
        encoded.ljust(64, b"\x00")
        + struct.pack("<HBB", len(encoded), kind, 1)
        + struct.pack("<3I", FREE, right, child)
        + bytes(36)
        + struct.pack("<IQ", start, size)
    )


def make_ole_file(streams: dict[str, bytes]) -> bytes:
    """
    스트림들을 담은 OLE 파일을 만든다. 저장소는 한 단계("저장소/스트림")까지 쓴다.

    :param streams: 경로별 내용.
    :return: OLE 파일 bytes.
    """

    chains: list[int] = []
    body = b""
    positions = {}
    for path, content in streams.items():
        content = content.ljust(MIN_STREAM_SIZE, b"\x00")
        sectors = -(-len(content) // SECTOR_SIZE)
        start = len(chains)
        chains += [*range(start + 1, start + sectors), END_OF_CHAIN]
        body += content.ljust(sectors * SECTOR_SIZE, b"\x00")
        positions[path] = (start, len(content))

    # 항목 번호: 0은 루트, 그다음은 루트 바로 아래 항목, 그다음은 저장소 안의 항목이다.
    top = list(dict.fromkeys(path.split("/")[0] for path in streams))
    nested = [path for path in streams if "/" in path]
    numbers = {name: index + 1 for index, name in enumerate([*top, *nested])}
    entries = [directory_entry("Root Entry", ROOT, child=1, start=END_OF_CHAIN)]
    for index, name in enumerate(top):
        right = numbers[top[index + 1]] if index + 1 < len(top) else FREE
        inside = [path for path in nested if path.startswith(f"{name}/")]
        if inside:
            entries.append(directory_entry(name, STORAGE, right, numbers[inside[0]]))
        else:
            entries.append(directory_entry(name, STREAM, right, FREE, *positions[name]))

    for path in nested:
        siblings = [other for other in nested if other.split("/")[0] == path.split("/")[0]]
        position = siblings.index(path)
        right = numbers[siblings[position + 1]] if position + 1 < len(siblings) else FREE
        entries.append(directory_entry(path.split("/")[1], STREAM, right, FREE, *positions[path]))

    directory = b"".join(entries)
    directory_sectors = -(-len(directory) // SECTOR_SIZE)
    directory_start = len(chains)
    chains += [
        *range(directory_start + 1, directory_start + directory_sectors),
        END_OF_CHAIN,
    ]
    body += directory.ljust(directory_sectors * SECTOR_SIZE, b"\x00")

    fat_start = len(chains)
    fat_sectors = 1
    while (fat_start + fat_sectors) * 4 > fat_sectors * SECTOR_SIZE:
        fat_sectors += 1

    chains += [FAT_SECTOR] * fat_sectors
    chains += [FREE] * (fat_sectors * SECTOR_SIZE // 4 - len(chains))
    fat = struct.pack(f"<{len(chains)}I", *chains)

    fat_numbers = [*range(fat_start, fat_start + fat_sectors)]
    header = (
        b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
        + bytes(16)
        + struct.pack("<5H", 0x3E, 3, 0xFFFE, 9, 6)
        + bytes(6)
        + struct.pack("<4I", 0, fat_sectors, directory_start, 0)
        + struct.pack("<5I", MIN_STREAM_SIZE, END_OF_CHAIN, 0, END_OF_CHAIN, 0)
        + struct.pack("<109I", *fat_numbers, *[FREE] * (109 - fat_sectors))
    )

    return header + body + fat
