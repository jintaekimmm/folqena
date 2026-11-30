"""
독립 영상 인식기의 추가 공백만 비교하며 글자·기존 공백을 바꾸는 후보를 거절한다.
"""

from domain.common.symbol_spacing import SPACE_AFTER_SYMBOLS


def additional_word_spaces(original: str, candidate: str) -> str | None:
    """
    같은 글자열에서 기존 공백을 모두 유지하고 독립 인식기의 새 단어 경계만 더한 문구를 반환한다.

    두 문구의 공백 위치 합집합을 사용하고 기존 공백은 지우지 않는다. 독립 인식기에 없는 기존 공백은
    기호 뒤 간격 복원 대상 기호(SPACE_AFTER_SYMBOLS) 바로 뒤일 때만 허용한다. 그 외 위치의 불일치는
    독립 인식기의 단어 경계를 믿기 어렵다고 보고 거절한다.
    줄바꿈/탭·문자/대소문자/구두점 차이·추가 없음은 선택하지 않는다.
    원문을 정규화하거나 사전/정답 문구로 교정하지 않는다.

    :param original: 현재 실제 줄 인식 문구.
    :param candidate: 같은 영상 영역의 독립 인식기 문구.
    :return: 글자 합의와 추가 경계가 있으면 기존 공백에 새 경계를 더한 문구. 그 외 None.
    """

    if not original or len(original) > 2000 or len(candidate) > 2000:
        return None

    if any(char.isspace() and char != " " for char in original + candidate):
        return None

    if original.replace(" ", "") != candidate.replace(" ", ""):
        return None

    if original == candidate or candidate != candidate.strip():
        return None

    old: dict[int, int] = {}
    new: dict[int, int] = {}

    for text, counts in ((original, old), (candidate, new)):
        index = 0
        for char in text:
            if char == " ":
                counts[index] = counts.get(index, 0) + 1
            else:
                index += 1

    characters = original.replace(" ", "")
    for index, count in old.items():
        candidate_keeps_space = new.get(index, 0) >= count
        follows_spacing_symbol = 0 < index < len(characters) and (
            characters[index - 1] in SPACE_AFTER_SYMBOLS
        )
        if not candidate_keeps_space and not follows_spacing_symbol:
            return None

    added = [index for index in new if index not in old]
    if not added:
        return None

    boundaries = set(old) | set(new)
    output: list[str] = []

    for index, char in enumerate(characters):
        if index in boundaries:
            output.append(" " * max(old.get(index, 0), 1))

        output.append(char)

    if len(characters) in old:
        output.append(" " * old[len(characters)])

    return "".join(output)
