// 문서 분석 결과 보기(원본 페이지 이미지 위 출처 영역, 추출 본문·표, 검토 사유)를 한 루트 요소 안에 붙인다.
// 기존 검수 화면의 동작을 그대로 옮긴 모듈이다. 루트 안의 고정 id 요소만 쓰며, 문서 본문·파일 이름은
// textContent로만 넣고 HTML 문자열을 삽입하지 않는다. 이미지는 같은 출처 API의 PNG만 쓴다.
//
// mountViewer(root, {apiBase, call, explainError})는 {showPreview, clearPreview, current, …}를 돌려주고
// 같은 객체를 root.folqenaViewer에도 붙인다(브라우저 회귀 검사용).
// - apiBase: `/api/projects/{id}` (페이지 미리보기 요청 경로 앞부분)
// - call(path): 같은 출처 요청을 보내 성공 Response를 돌려주고 실패하면 오류를 던지는 함수
// - explainError(error): 오류를 한글 안내로 바꾸는 함수
// 화면을 떠날 때 clearPreview()로 이미지 임시 URL을 해제한다.

// 답변 값과 표 칸을 맞춰 볼 때 쓰는 최소 자릿수. 짧은 수(1, 12, 300)는 여러 칸에 흔해서 뺀다.
const ANSWER_VALUE_MIN_DIGITS = 4;
// 콤마 없는 네 자리 1900~2099는 연도로 보고 뺀다(표 머리글의 연도와 잘못 맞지 않도록).
const YEAR_PATTERN = /^(19|20)\d\d$/;
// "2023.10"처럼 연도와 월로 보이는 수. 소수로 보고 끝의 0을 지우면 2023.1과 같아지므로 그대로 둔다.
const YEAR_MONTH_PATTERN = /^(19|20)\d\d\.(0?[1-9]|1[0-2])$/;
// 앞 갈래: 같은 구분 기호(. - /)로 셋 이상 이어진 날짜·전화번호는 쪼개지 않고 한 값으로 읽는다.
// 뒤 갈래: 콤마 묶음이나 소수점을 포함한 숫자 하나.
const NUMBER_PATTERN = /\d+([.\-/])\d+(?:\1\d+)+|\d[\d,]*(?:\.\d+)?/g;

// 찾은 숫자 글자를 비교용 값으로 바꾼다. 날짜·전화번호는 구분 기호를 "-"로 맞추고("2023.12.31" → "2023-12-31"),
// 숫자는 콤마와 소수점 끝의 0을 지운다("1,443,510.00" → "1443510").
function comparableNumber(raw, separator) {
    if (separator) {
        return raw.replaceAll(separator, '-');
    }
    const value = raw.replaceAll(',', '');
    if (YEAR_MONTH_PATTERN.test(value) || !value.includes('.')) {
        return value;
    }
    return value.replace(/\.?0+$/, '');
}

// 글자 비교에 쓰는 칸 글자의 최소 길이(공백 제외). "합계", "구분" 같은 짧은 머리글이 답변 문장에 섞여
// 잘못 맞지 않도록 짧은 칸은 뺀다.
const ANSWER_TEXT_MIN_LENGTH = 4;
// 글자(한글·영문)가 하나도 없는 칸은 글자 비교에서 뺀다. 숫자 칸은 숫자 비교 규칙(자릿수·연도)만 따른다.
const LETTER_PATTERN = /[A-Za-z가-힣]/;

// 공백을 모두 지운 글. 띄어쓰기만 다른 칸 글자와 답변을 같은 것으로 본다.
function withoutSpaces(text) {
    return (text || '').replace(/\s+/g, '');
}

// 칸 글자 전체가 답변 안에 그대로 들어 있는지 본다. 글자가 있는 4자 이상 칸만 비교한다.
function answerContainsCellText(answerCompact, cellText) {
    const cellCompact = withoutSpaces(cellText);
    if (cellCompact.length < ANSWER_TEXT_MIN_LENGTH || !LETTER_PATTERN.test(cellCompact)) {
        return false;
    }
    return answerCompact.includes(cellCompact);
}

// 글에서 표 칸과 맞춰 볼 숫자를 뽑아 비교용 값으로 돌려준다. 자릿수가 모자라거나 연도로 보이는 수는 넣지 않는다.
// 예: "1,443,510원, 2023년, 2023.12.31" → {"1443510", "2023-12-31"}.
export function answerNumbers(text) {
    const values = new Set();
    for (const match of (text || '').matchAll(NUMBER_PATTERN)) {
        const raw = match[0].replace(/[,.]+$/, '');
        const digits = raw.replace(/\D/g, '').length;
        if (digits >= ANSWER_VALUE_MIN_DIGITS && !YEAR_PATTERN.test(raw)) {
            values.add(comparableNumber(raw, match[1]));
        }
    }
    return values;
}

// 루트 요소 안에서 분석 결과 보기를 시작하고 표시·정리 함수를 돌려준다.
export function mountViewer(root, {apiBase, call, explainError}) {
    // 루트 안의 고정 id 요소를 찾는다.
    function byId(id) {
        return root.querySelector(`#${id}`);
    }

    const result = byId('result');
    const answerValueNote = byId('answer-value-note');

    // 저장된 인식 좌표와 문서 구조를 보기별 항목으로 변환한다. 없는 텍스트 위치를 셀 경계로 채우지 않는다.

    // 좌상단 페이지 좌표의 실제 다각형으로 출처 범위를 만든다.
    function polygonSource(pageNo, polygon) {
        const xs = polygon.map(point => point[0]);
        const ys = polygon.map(point => point[1]);
        return {page_no: pageNo, polygon,
            bbox: {l: Math.min(...xs), t: Math.min(...ys), r: Math.max(...xs), b: Math.max(...ys), coord_origin: 'TOPLEFT'}};
    }

    // 예전 결과의 원래 OCR/내장 텍스트 줄을 실제 사각형 좌표와 함께 변환한다.
    function originalTextEntries(payload, pageNo) {
        if (payload.recognition) {
            return recognitionEntries(payload.recognition.raw_lines, pageNo, false);
        }
        const height = payload.document.pages?.[pageNo]?.size?.height;
        return (payload.structure?.raw_ocr_pages?.[pageNo] || []).map((line, index) => {
            const polygon = [0, 1, 2, 3].map(corner => [line.rect[`r_x${corner}`],
                line.rect.coord_origin === 'BOTTOMLEFT' ? height - line.rect[`r_y${corner}`] : line.rect[`r_y${corner}`]]);
            return {self_ref: `raw:${pageNo}:${index}`, label: line.from_ocr ? 'ocr_line' : 'native_line',
                text: line.text, prov: [polygonSource(pageNo, polygon)],
                recognition: {confidence: line.from_ocr ? line.confidence : null,
                    source: line.from_ocr ? 'page_ocr' : 'native_text'}};
        }).filter(entry => entry.text?.trim());
    }

    // 실제 저장 데이터가 있는 보기만 사용할 수 있게 한다. 빈 배열도 검사가 수행된 결과다.
    function previewModeAvailable(payload, mode) {
        if (mode === 'original') {
            return Boolean(payload.recognition || payload.structure?.raw_ocr_pages);
        }
        if (mode === 'selected') {
            return Boolean(payload.recognition);
        }
        return true;
    }

    // 새 계약의 실제 원래/선택 줄을 내용·좌표·출처가 같은 화면 항목으로 변환한다.
    function recognitionEntries(lines, pageNo, selected) {
        return (lines || []).filter(line => line.page_no === pageNo).map(line => ({
            self_ref: line.id, ownerRef: line.item_ref, label: selected ? 'selected_line' :
                (line.source === 'native_text' ? 'native_line' : 'ocr_line'),
            text: line.text, prov: [polygonSource(pageNo, line.polygon)], recognition: line,
        }));
    }

    // 줄 위치가 없는 선택 문구는 실제 페이지 소속만 표시하고 셀 경계로 대신 채우지 않는다.
    function unlocatedEntries(payload, pageNo) {
        return (payload.recognition?.unlocated || []).flatMap(item => {
            const parts = item.item_ref.split('/data/table_cells/');
            const table = parts.length === 2 ? payload.document.tables.find(value => value.self_ref === parts[0]) : null;
            const entry = table ? table.data.table_cells[Number(parts[1])] :
                payload.document.texts.find(value => value.self_ref === item.item_ref);
            const prov = (table?.prov || entry?.prov || []).filter(value => value.page_no === pageNo).map(value => ({page_no: value.page_no}));
            const pageUnknown = !(table?.prov || entry?.prov || []).length;
            const firstPage = Math.min(...Object.keys(payload.document.pages).map(Number));
            return entry && (prov.length || (pageUnknown && pageNo === firstPage)) ?
                [{self_ref: item.item_ref, label: 'unlocated_text', unlocatedGlobal: pageUnknown,
                    text: entry.text, prov, recognition: {confidence: null, source: 'unlocated'},
                    unlocatedReview: payload.unlocated_review?.items.find(value => value.item_ref === item.item_ref)}] : [];
        });
    }

    // 표 구조 보기에서만 실제 셀 경계와 행열을 펼치며 나머지 문서 항목과 혼동하지 않는다.
    function tableCellEntries(table, pageNo) {
        const source = table.prov?.find(value => value.page_no === pageNo);
        const cells = table.data?.table_cells || [];
        if (!pageNo || !source || table.prov.length !== 1 || !cells.length || cells.some(cell => !cell.bbox)) {
            return [table];
        }
        return cells.slice(0, 5000).map((cell, index) => ({
            self_ref: `${table.self_ref}/data/table_cells/${index}`, label: 'table_cell', text: cell.text,
            cellInfo: `${cell.start_row_offset_idx + 1}행 · ${cell.start_col_offset_idx + 1}열`,
            prov: [{page_no: pageNo, bbox: cell.bbox}],
        }));
    }

    // 읽기 블록과 같은 참조·순서로 레이아웃을 만들고 조립 문단의 영역은 구조 bbox로 구분한다.
    function readingLayoutEntries(payload, pageNo) {
        const byRef = new Map(documentItemsInOrder(payload.document).map(entry => [entry.self_ref, entry]));
        return payload.reading.blocks.flatMap(block => {
            const items = block.source_refs.map(ref => byRef.get(ref)).filter(Boolean);
            if (items.length === 1) {
                return [{...items[0], source_refs: block.source_refs}];
            }
            const height = payload.document.pages?.[pageNo]?.size?.height;
            const boxes = items.flatMap(item => (item.prov || []).filter(source => source.page_no === pageNo)).map(source => {
                const box = source.bbox;
                return {l: box.l, r: box.r, t: box.coord_origin === 'BOTTOMLEFT' ? height - box.t : box.t,
                    b: box.coord_origin === 'BOTTOMLEFT' ? height - box.b : box.b};
            });
            if (!boxes.length) {
                return [];
            }
            const bbox = {l: Math.min(...boxes.map(box => box.l)), t: Math.min(...boxes.map(box => box.t)),
                r: Math.max(...boxes.map(box => box.r)), b: Math.max(...boxes.map(box => box.b)), coord_origin: 'TOPLEFT'};
            return [{self_ref: block.id, source_refs: block.source_refs, label: 'paragraph', text: block.text,
                prov: [{page_no: pageNo, bbox}]}];
        });
    }

    // 문서 구조·OCR·원본 모드를 같은 저장 결과에서 만들며 이 함수에서는 네트워크를 호출하지 않는다.
    function previewEntries(payload, pageNo, mode) {
        if (mode === 'selected') {
            return [...recognitionEntries(payload.recognition?.selected_lines, pageNo, true), ...unlocatedEntries(payload, pageNo)];
        }
        if (mode === 'original') {
            return originalTextEntries(payload, pageNo);
        }
        if (mode === 'image') {
            return [];
        }
        const ordered = documentItemsInOrder(payload.document);
        if (mode === 'table') {
            return ordered.filter(item => item.data).flatMap(table => tableCellEntries(table, pageNo));
        }
        if (mode === 'paragraph') {
            return ordered.filter(item => !item.data && ['text', 'paragraph', 'list_item'].includes(item.label));
        }
        if (mode === 'layout' && payload.reading) {
            return readingLayoutEntries(payload, pageNo);
        }
        return ordered;
    }


    // 저장된 문서 참조로 연속 본문을 표시한다. 원문 HTML과 임의 좌표는 만들지 않는다.
    const readingContent = byId('reading-content');
    const readingMode = byId('reading-mode');
    const readingDescription = byId('reading-description');

    // 조립 계약이 없는 호환 결과는 기존 구조를 표시하며 문단을 새로 추정하지 않는다.
    function readingBlocks(payload) {
        if (payload.reading) {
            return payload.reading.blocks;
        }
        return documentItemsInOrder(payload.document).map((entry, index) => ({
            id: `legacy:${index}`, kind: entry.label, source_refs: [entry.self_ref],
            line_ids: [], page_nos: [...new Set((entry.prov || []).map(source => source.page_no))],
            text: entry.text || '', heading_level: ['title', 'section_header'].includes(entry.label) ? entry.level || 1 : null, assembly: 'existing_block',
        }));
    }

    // 같은 실제 참조를 가진 본문 블록과 표 셀을 강조한다.
    function highlightReadingSource(reference) {
        const parent = reference?.split('/data/table_cells/')[0];
        for (const block of readingContent.querySelectorAll('.reading-block')) {
            block.classList.toggle('selected', JSON.parse(block.dataset.refs).includes(parent));
        }
        for (const cell of readingContent.querySelectorAll('[data-cell-ref]')) {
            cell.classList.toggle('selected', cell.dataset.cellRef === reference);
        }
    }

    // 현재 원본 표시를 바꾸지 않고 본문의 실제 출처만 강조한다.
    function focusReadingSource(reference, lineId = null, references = [reference]) {
        highlightReadingSource(reference);
        const owners = new Set(references);
        const tables = new Set(references.map(ref => ref.split('/data/table_cells/')[0]));
        const indices = new Set();
        for (const card of itemsPanel.querySelectorAll('.text-item')) {
            const match = lineId && previewMode.value === 'selected' ? card.dataset.itemRef === lineId :
                owners.has(card.dataset.ownerRef) || owners.has(card.dataset.itemRef) ||
                (previewMode.value === 'layout' && JSON.parse(card.dataset.sourceRefs || '[]').some(ref => tables.has(ref)));
            if (match) {
                indices.add(card.dataset.sourceIndex);
            }
        }
        for (const element of root.querySelectorAll('[data-source-index]')) {
            element.classList.toggle('selected', indices.has(element.dataset.sourceIndex));
        }
        const box = [...overlay.querySelectorAll('.source-box')].find(element => indices.has(element.dataset.sourceIndex));
        if (box) {
            scrollWithinPanel(imageViewport, box);
        }
    }

    // Word 메모는 "[author: 이름, time: 시각]: 내용" 형식으로 저장된다. 표시할 때만 작성자·시각과 내용을 나눈다.
    const COMMENT_PATTERN = /^\[author: (.*?), time: ([^\]]*)\]: ([\s\S]*)$/;

    // 본문이 아닌 글(메모·발표자 노트·그림 OCR)의 출처를 항목 참조별로 모은다. 저장 JSON은 바꾸지 않는다.
    function textOrigins(payload) {
        const origins = new Map();
        const notesKind = payload.office?.format === 'pptx' ? 'speaker_notes' : 'comment';
        for (const item of payload.document.texts || []) {
            if (item.content_layer === 'notes') {
                origins.set(item.self_ref, {kind: notesKind});
            }
        }
        for (const picture of payload.office_image_ocr?.pictures || []) {
            origins.set(picture.text_ref, {kind: 'image_ocr', lowConfidence: picture.low_confidence_lines > 0});
        }
        return origins;
    }

    // 출처 표시 이름과 표시할 문구를 정한다. 메모는 작성자·날짜를 이름에 붙이고 문구에서는 뺀다.
    function originView(origin, text) {
        if (origin.kind === 'comment') {
            const match = COMMENT_PATTERN.exec(text || '');
            if (match) {
                const day = match[2].slice(0, 10);
                return {label: ['메모', match[1], day].filter(Boolean).join(' · '), text: match[3]};
            }
            return {label: '메모', text};
        }
        if (origin.kind === 'speaker_notes') {
            return {label: '발표자 노트', text};
        }
        return {label: origin.lowConfidence ? '그림 속 글자 · OCR · 낮은 신뢰도 포함' : '그림 속 글자 · OCR', text};
    }

    // 줄의 문구와 실제 위치 참조를 유지하고 위치 없는 문구도 본문에 남긴다.
    function appendReadingLines(container, entry, payload, displayText = null) {
        const lines = (payload.recognition?.selected_lines || []).filter(line => line.item_ref === entry.self_ref);
        if (!lines.length) {
            if (!entry.text?.trim()) {
                return;
            }
            const text = document.createElement('div');
            text.className = 'reading-line';
            text.textContent = displayText ?? entry.text ?? '';
            container.append(text);
            return;
        }
        for (const line of lines) {
            const text = document.createElement('button');
            text.type = 'button';
            text.className = 'reading-line';
            text.textContent = line.text;
            // 같은 줄의 실제 원본 영역을 선택하며 상위 블록 클릭과 중복 처리하지 않는다.
            text.onclick = event => {
                event.stopPropagation();
                focusReadingSource(entry.self_ref, line.id);
            };
            container.append(text);
        }
    }

    // 표는 셀 격자를 다시 그리지 않는다(병합·빈 칸 추정이 틀리면 원본과 달라 보이므로).
    // 인식된 글자를 행 순서 텍스트로 보여 준다. 표 모양은 왼쪽 원본 이미지에서 본다.
    function appendReadingTable(container, table) {
        appendTableRowsText(container, table);
    }

    // 표 셀 글자를 행 순서로 모아 한 행을 "셀 · 셀" 한 줄로 만든다. 병합 셀은 시작 행에 한 번만 나온다.
    // 결과는 {row, text} 목록이다(row는 표의 행 번호).
    function tableRowsText(table) {
        const rows = new Map();
        for (const cell of table?.data?.table_cells || []) {
            const text = (cell.text || '').trim();
            if (!text) {
                continue;
            }
            const row = cell.start_row_offset_idx ?? 0;
            if (!rows.has(row)) {
                rows.set(row, []);
            }
            rows.get(row).push({column: cell.start_col_offset_idx ?? 0, text});
        }
        return [...rows.entries()].sort((a, b) => a[0] - b[0]).map(([row, cells]) => ({
            row, text: cells.sort((a, b) => a.column - b.column).map(cell => cell.text).join(' · '),
        }));
    }

    // 인식된 표 글자를 행 순서 텍스트로 붙인다.
    function appendTableRowsText(container, table) {
        const lines = tableRowsText(table);
        const block = document.createElement('div');
        block.className = 'table-text';
        const caption = document.createElement('small');
        caption.textContent = lines.length ? '표에서 인식한 글자(행 순서)' : '표에서 인식한 글자 없음';
        block.append(caption);
        for (const line of lines) {
            const row = document.createElement('p');
            row.textContent = line.text;
            row.dataset.tableRow = line.row;
            block.append(row);
        }
        container.append(block);
    }

    // 페이지·구조 순서를 유지한 연속 본문을 만들며 표와 다른 블록의 텍스트를 합치지 않는다.
    function renderReadingContent() {
        readingContent.replaceChildren();
        const payload = selectedPayload;
        if (!payload) {
            return;
        }
        const pageNo = Number(pageSelect.value);
        const firstPage = Math.min(...Object.keys(payload.document.pages || {}).map(Number));
        const entries = documentItemsInOrder(payload.document);
        const byRef = new Map(entries.map(entry => [entry.self_ref, entry]));
        const descriptions = {
            lines: '저장된 구조 순서의 텍스트 줄입니다. 표는 인식 글자를 행 순서로 보여 줍니다.',
            paragraphs: '같은 부모·페이지의 정렬된 인접 본문을 문단으로 묶습니다. 표·다른 단·제목은 합치지 않습니다.',
            structure: '제목·목록·문단·표·그림을 저장된 구조 순서로 표시합니다.',
        };
        readingDescription.textContent = descriptions[readingMode.value];
        if (!payload.reading) {
            readingDescription.textContent += ' 이전 결과의 기존 구조를 사용하며 추가 문단 조립 정보는 없습니다.';
        } else {
            readingDescription.textContent += payload.reading_source === 'derived' ?
                ' 기존 결과에서 조립했으며 저장 객체는 보존됩니다.' : ' 저장된 본문 조립 결과입니다.';
        }
        const origins = textOrigins(payload);
        let shown = 0;
        for (const block of readingBlocks(payload)) {
            if (block.page_nos.length ? !block.page_nos.includes(pageNo) : pageNo && pageNo !== firstPage) {
                continue;
            }
            if (shown++ >= 5000) {
                readingDescription.textContent += ' 표시 상한5000블록입니다. 전체는 JSON으로 확인하세요.';
                break;
            }
            const sources = block.source_refs.map(ref => byRef.get(ref)).filter(Boolean);
            // 메모·발표자 노트·그림 OCR 글은 본문과 구분해 이름표와 다른 테두리로 보여 준다(검색·청킹은 그대로).
            const origin = origins.get(block.source_refs[0]);
            const view = origin ? originView(origin, block.text) : null;
            const section = document.createElement('section');
            section.className = `reading-block reading-${block.kind}${origin ? ` reading-origin reading-origin-${origin.kind}` : ''}`;
            section.dataset.refs = JSON.stringify(block.source_refs);
            section.dataset.readingId = block.id;
            section.tabIndex = 0;
            // 블록을 선택해도 원본 표시 모드와 확대는 유지한다.
            section.onclick = () => focusReadingSource(block.source_refs[0], null, block.source_refs);
            section.onkeydown = event => {
                if (event.target === section && ['Enter', ' '].includes(event.key)) {
                    event.preventDefault();
                    focusReadingSource(block.source_refs[0], null, block.source_refs);
                }
            };
            if (!block.page_nos.length && pageNo) {
                const notice = document.createElement('small');
                notice.textContent = '페이지 출처 없음';
                section.append(notice);
            }
            if (block.kind === 'table') {
                appendReadingTable(section, sources[0]);
            } else if (block.kind === 'picture') {
                const figure = document.createElement('p');
                figure.textContent = '그림 영역(사진·로고·도장 등) · 글자로 옮기지 않았습니다. 누르면 왼쪽 원본에서 위치를 표시합니다.';
                section.append(figure);
                section.addEventListener('click', () => showPictureOnOriginal(block));
                section.addEventListener('keydown', event => {
                    if (event.target === section && ['Enter', ' '].includes(event.key)) {
                        showPictureOnOriginal(block);
                    }
                });
            } else if (readingMode.value === 'lines') {
                for (const source of sources) {
                    const sourceOrigin = origins.get(source.self_ref);
                    appendReadingLines(section, source, payload, sourceOrigin ? originView(sourceOrigin, source.text).text : null);
                }
            } else {
                const tag = block.heading_level ? `h${Math.min(6, block.heading_level)}` : 'p';
                const text = document.createElement(tag);
                text.textContent = view ? view.text : block.text;
                if (block.kind === 'list_item') {
                    text.setAttribute('role', 'listitem');
                }
                section.append(text);
            }
            if (readingMode.value === 'structure') {
                const label = document.createElement('small');
                label.textContent = `${shown} · ${itemLabels[block.kind] || block.kind}${block.assembly === 'adjacent_text' ? ' · 인접 본문 조립' : ''}`;
                section.prepend(label);
            }
            if (view) {
                const badge = document.createElement('span');
                badge.className = 'reading-origin-label';
                badge.textContent = view.label;
                section.prepend(badge);
            }
            readingContent.append(section);
        }
        if (!shown) {
            readingContent.textContent = '이 페이지에 표시할 본문이 없습니다.';
        }
    }

    // 본문 보기 변경은 저장 JSON만 사용하며 원본 이미지나 OCR을 요청하지 않는다.
    readingMode.addEventListener('change', renderReadingContent);


    // 권한이 확인된 JSON과 PNG만 사용해 페이지별 본문·표·출처를 표시한다. HTML 문자열은 삽입하지 않는다.
    const preview = byId('preview');
    const pageSelect = byId('page-select');
    const previousPage = byId('page-prev');
    const nextPage = byId('page-next');
    const previewStatus = byId('preview-status');
    const itemsPanel = byId('extracted-items');
    const viewer = root.querySelector('.viewer');
    const imagePanel = byId('page-image');
    const raster = byId('page-raster');
    const overlay = byId('source-overlay');
    const imageViewport = byId('image-viewport');
    const zoomSelect = byId('preview-zoom');
    const previewMode = byId('preview-mode');
    const modeDescription = byId('preview-mode-description');
    let selectedDocument = null;
    let selectedPayload = null;
    let imageUrl = null;
    let previewVersion = 0;
    const itemLabels = {text: '본문', paragraph: '문단', section_header: '제목', title: '제목', table: '표', table_cell: '표 셀', list_item: '목록', caption: '설명'};
    Object.assign(itemLabels, {picture: '그림', page_header: '머리말', page_footer: '꼬리말'});
    Object.assign(itemLabels, {ocr_line: '원래 OCR 줄', native_line: '내장 텍스트 줄'});
    Object.assign(itemLabels, {selected_line: '선택된 텍스트 줄', unlocated_text: '선택된 문구 · 줄 위치 없음'});
    // 문서/키 변경 때 이전 문서 내용과 blob URL을 제거하고 진행 중 응답을 무효화한다.
    function clearPreview() {
        previewVersion += 1;
        selectedDocument = null;
        selectedPayload = null;
        preview.hidden = true;
        imagePanel.hidden = true;
        raster.removeAttribute('src');
        itemsPanel.replaceChildren();
        readingContent.replaceChildren();
        readingDescription.textContent = '';
        overlay.replaceChildren();
        modeDescription.textContent = '';
        result.textContent = '';
        answerValueNote.hidden = true;

        if (imageUrl) {
            URL.revokeObjectURL(imageUrl);
            imageUrl = null;
        }
    }

    // 문서 전체 OCR 신뢰도(OCR 모델이 낸 줄 점수의 평균, 정답과 대조한 값이 아님)를 한 줄로 만든다. OCR을 안 썼으면 그렇게 알린다.
    function accuracySummary(payload) {
        const lines = (payload.recognition?.selected_lines || []).filter(line => line.from_ocr && Number.isFinite(line.confidence));
        const legacy = (payload.ocr?.items || []).filter(item => Number.isFinite(item.confidence));
        const scores = lines.length ? lines.map(line => line.confidence) : legacy.map(item => item.confidence);
        if (!scores.length) {
            // Office 문서는 본문을 파일의 글자로 읽고, 그림 속 글자만 OCR로 읽는다(그림별 최저 점수만 남는다).
            const pictures = payload.office_image_ocr?.pictures || [];
            if (pictures.length) {
                const lowest = Math.min(...pictures.map(picture => picture.min_confidence));
                return `본문은 파일의 글자를 그대로 읽었고, 그림 ${pictures.length}개의 글자는 OCR로 읽었습니다(그림 OCR 최저 점수 ${(lowest * 100).toFixed(1)}%).`;
            }
            return 'OCR 미사용: 내장 텍스트를 그대로 읽었습니다.';
        }
        const average = scores.reduce((total, value) => total + value, 0) / scores.length;
        return `평균 OCR 신뢰도 ${(average * 100).toFixed(1)}% · OCR 줄 ${scores.length}개 기준`;
    }

    // 페이지 번호를 형식에 맞는 이름으로 바꾼다: PPTX는 슬라이드, XLSX는 시트(이름 포함), 그 밖은 페이지.
    function pageLabel(payload, number) {
        if (payload.office?.format === 'pptx') {
            return `슬라이드 ${number}`;
        }
        if (payload.office?.format === 'xlsx') {
            const sheet = payload.office.sheets?.find((entry) => entry.page_no === number);
            return sheet ? `시트 ${number} · ${sheet.name}` : `시트 ${number}`;
        }
        return `${number}페이지`;
    }

    // 출처가 없는 DOCX에 페이지 번호를 만들지 않고 실제 페이지 목록만 선택지로 만든다.
    function showPreview(item, payload, initialPage = null) {
        clearPreview();
        selectedDocument = item;
        selectedPayload = payload;
        for (const option of previewMode.options) {
            option.disabled = !previewModeAvailable(payload, option.value);
        }
        previewMode.value = previewModeAvailable(payload, 'selected') ? 'selected' :
            (previewModeAvailable(payload, 'original') ? 'original' : 'layout');
        preview.hidden = false;
        byId('preview-title').textContent = item.filename;
        byId('parser-info').textContent = `${payload.parser.name} ${payload.parser.version}${payload.ocr?.used ? ` · OCR ${payload.ocr.engine} ${payload.ocr.version}` : ''}`;
        result.textContent = JSON.stringify(payload, null, 2);
        byId('accuracy-summary').textContent = accuracySummary(payload);
        pageSelect.replaceChildren();
        const pages = Object.keys(payload.document.pages || {}).map(Number).filter(Number.isInteger).sort((a, b) => a - b);

        if (!pages.length) {
            pages.push(0);
        }

        for (const number of pages) {
            const option = document.createElement('option');
            option.value = number;
            option.textContent = number ? pageLabel(payload, number) : '페이지 정보 없음';
            pageSelect.append(option);
        }

        // 처음 열 쪽을 정한 뒤 한 번만 그린다(미리보기 렌더는 동시 1개라 두 번 요청하면 거절된다).
        if (initialPage && pages.includes(Number(initialPage))) {
            pageSelect.value = String(initialPage);
        }
        renderSelectedPage();
    }

    // 선택한 출처 카드와 SVG 영역을 함께 강조하며 본문을 실행하지 않는다.
    function selectSource(index) {
        for (const element of root.querySelectorAll('[data-source-index]')) {
            element.classList.toggle('selected', element.dataset.sourceIndex === String(index));
        }

        const card = itemsPanel.querySelector(`[data-source-index="${index}"]`);
        const box = overlay.querySelector(`[data-source-index="${index}"]`);
        if (card) {
            highlightReadingSource(card.dataset.ownerRef || JSON.parse(card.dataset.sourceRefs || '[]')[0] || card.dataset.itemRef);
        }

        if (card) {
            scrollWithinPanel(itemsPanel, card);
        }
        if (box) {
            scrollWithinPanel(imageViewport, box);
        }
    }

    // 표 셀 참조(`#/tables/0/data/table_cells/3`)를 표 참조와 셀 번호로 나눈다. 셀 참조가 아니면 null.
    function splitCellRef(reference) {
        const parts = (reference || '').split('/data/table_cells/');
        return parts.length === 2 ? {table: parts[0], index: Number(parts[1])} : null;
    }

    // 표 셀 참조들이 걸친 행 번호를 표마다 모은다(병합 셀은 걸친 행 모두).
    function citedTableRows(cellRefs) {
        const tables = new Map((selectedPayload?.document?.tables || []).map(table => [table.self_ref, table]));
        const rows = new Map();
        for (const reference of cellRefs) {
            const parts = splitCellRef(reference);
            const cell = tables.get(parts.table)?.data?.table_cells?.[parts.index];
            if (!cell) {
                continue;
            }
            if (!rows.has(parts.table)) {
                rows.set(parts.table, new Set());
            }
            for (let row = cell.start_row_offset_idx; row < cell.end_row_offset_idx; row += 1) {
                rows.get(parts.table).add(row);
            }
        }
        return rows;
    }

    // 지금 쪽에 있는 표의 인용한 셀 좌표를 원본 위 강조 영역으로 그린다. 표가 이 쪽에 없거나 인용한 셀 중
    // 좌표가 없는 셀이 있으면 아무것도 그리지 않고 false를 돌려준다(호출자가 표 전체로 대신 강조한다).
    function drawCitedCells(tableRef, cellRefs) {
        const pageNo = Number(pageSelect.value);
        const size = selectedPayload?.document?.pages?.[pageNo]?.size;
        const table = (selectedPayload?.document?.tables || []).find(item => item.self_ref === tableRef);
        const onPage = table?.prov?.length === 1 && table.prov[0].page_no === pageNo;
        const cited = cellRefs.map(splitCellRef).filter(parts => parts.table === tableRef)
            .map(parts => table?.data?.table_cells?.[parts.index]);
        if (!size || !onPage || !cited.length || cited.some(cell => !cell?.bbox)) {
            return false;
        }
        for (const cell of cited) {
            appendFocusBox(cell.bbox, size, 'cited-cell');
        }
        return true;
    }

    // 강조용 영역 하나를 원본 위에 그린다(누를 수 없는 표시). 다음 강조 때 .focus-box로 함께 지운다.
    function appendFocusBox(box, size, kind) {
        const top = box.coord_origin === 'BOTTOMLEFT' ? size.height - box.t : box.t;
        const bottom = box.coord_origin === 'BOTTOMLEFT' ? size.height - box.b : box.b;
        const rectangle = document.createElementNS('http://www.w3.org/2000/svg', 'rect');
        rectangle.setAttribute('x', Math.min(box.l, box.r));
        rectangle.setAttribute('y', Math.min(top, bottom));
        rectangle.setAttribute('width', Math.abs(box.r - box.l));
        rectangle.setAttribute('height', Math.max(1, Math.abs(bottom - top)));
        rectangle.setAttribute('class', `source-box focus-box ${kind} selected`);
        overlay.append(rectangle);
    }

    // 인용한 표 칸 가운데 답변과 같은 값을 가진 칸을 찾는다. 숫자가 같은 칸, 또는 칸 글자 전체가 답변에 그대로
    // 들어 있는 칸이다. 나뉜 표처럼 셀 참조가 있으면 그 셀만, 표 참조만 있으면 표의 모든 칸을 본다.
    // 결과는 {table, cell} 목록이다.
    function answerValueCells(references, answerText) {
        const values = answerNumbers(answerText);
        const answerCompact = withoutSpaces(answerText);
        const tables = new Map((selectedPayload?.document?.tables || []).map(table => [table.self_ref, table]));
        const citedCells = new Map();
        for (const reference of references) {
            const parts = splitCellRef(reference);
            const tableRef = parts ? parts.table : reference;
            if (!tables.has(tableRef)) {
                continue;
            }
            if (!citedCells.has(tableRef)) {
                citedCells.set(tableRef, new Set());
            }
            if (parts) {
                citedCells.get(tableRef).add(parts.index);
            }
        }
        const found = [];
        for (const [tableRef, indexes] of citedCells) {
            const table = tables.get(tableRef);
            table.data.table_cells.forEach((cell, index) => {
                const cited = indexes.size === 0 || indexes.has(index);
                const sameValue = [...answerNumbers(cell.text)].some(value => values.has(value)) ||
                    answerContainsCellText(answerCompact, cell.text);
                if (cited && sameValue) {
                    found.push({table, cell});
                }
            });
        }
        return found;
    }

    // 답변 값과 같은 칸을 원본 위(.answer-cell)와 본문 표 행 줄(.answer-value)에 따로 진하게 표시하고 안내를
    // 보인다. 같은 값이 여러 칸에 있으면 모두 표시한다. 맞는 칸이 없으면 아무것도 바꾸지 않는다.
    function markAnswerCells(references, answerText) {
        readingContent.querySelectorAll('.answer-value').forEach(element => element.classList.remove('answer-value'));
        answerValueNote.hidden = true;
        const found = answerText ? answerValueCells(references, answerText) : [];
        if (!found.length) {
            return;
        }
        const pageNo = Number(pageSelect.value);
        const size = selectedPayload?.document?.pages?.[pageNo]?.size;
        const rowsByTable = new Map();
        for (const {table, cell} of found) {
            const onPage = table.prov?.length === 1 && table.prov[0].page_no === pageNo;
            if (size && onPage && cell.bbox) {
                appendFocusBox(cell.bbox, size, 'answer-cell');
            }
            if (!rowsByTable.has(table.self_ref)) {
                rowsByTable.set(table.self_ref, new Set());
            }
            rowsByTable.get(table.self_ref).add(cell.start_row_offset_idx ?? 0);
        }
        for (const block of readingContent.querySelectorAll('.reading-block')) {
            const tableRef = JSON.parse(block.dataset.refs).find(ref => rowsByTable.has(ref));
            for (const line of tableRef ? block.querySelectorAll('[data-table-row]') : []) {
                line.classList.toggle('answer-value', rowsByTable.get(tableRef).has(Number(line.dataset.tableRow)));
            }
        }
        answerValueNote.hidden = false;
    }

    // 그림 블록을 누르면 원본에서 그 그림 위치를 보여 준다. 지금 보기(레이아웃 등)에 그림 영역이 있어 이미
    // 강조됐으면 그것을 쓰고, 없으면(텍스트 줄 보기 등) 그림 좌표로 영역을 따로 그린다. 그 뒤 원본 패널만
    // 그 영역으로 스크롤한다. 그림이 이 쪽에 없거나 좌표가 없으면 아무것도 그리지 않는다.
    function showPictureOnOriginal(block) {
        overlay.querySelectorAll('.focus-box').forEach(element => element.remove());
        const pageNo = Number(pageSelect.value);
        const size = selectedPayload?.document?.pages?.[pageNo]?.size;
        const pictures = selectedPayload?.document?.pictures || [];
        if (!overlay.querySelector('.source-box.selected') && size) {
            for (const reference of block.source_refs) {
                const picture = pictures.find(item => item.self_ref === reference);
                for (const prov of picture?.prov || []) {
                    if (prov.page_no === pageNo && prov.bbox) {
                        appendFocusBox(prov.bbox, size, 'picture-box');
                    }
                }
            }
        }
        const box = overlay.querySelector('.source-box.selected');
        if (box) {
            scrollWithinPanel(imageViewport, box);
        }
    }

    // 채팅 인용처럼 문서 참조 여러 개로 본문 블록·인식 항목·원본 영역을 함께 강조하고, 첫 블록과 첫 영역이
    // 보이게 각 패널만 스크롤한다. 원본 이미지가 아직 없으면 이미지가 뜬 뒤 한 번 영역으로 스크롤한다.
    // 셀 참조가 있는 표(나뉜 표의 일부 행 인용)는 표 전체 대신 그 행 줄과 그 셀 영역만 강조한다.
    // 그 셀에 맞는 원본 영역이 하나도 없으면(구조 보기 등) 표 영역 전체로 대신한다.
    // 이 쪽에 맞는 항목이 없으면 아무것도 강조하지 않는다.
    function focusReferences(references, answerText = '') {
        const cellRefs = references.filter(reference => splitCellRef(reference));
        const rowsByTable = citedTableRows(cellRefs);
        const whole = new Set(references.filter(reference => !splitCellRef(reference) && !rowsByTable.has(reference)));
        const cells = new Set(cellRefs);

        const blocks = [...readingContent.querySelectorAll('.reading-block')];
        for (const block of blocks) {
            const blockRefs = JSON.parse(block.dataset.refs);
            const partTable = blockRefs.find(ref => rowsByTable.has(ref));
            block.classList.toggle('selected', blockRefs.some(ref => whole.has(ref)));
            block.classList.toggle('selected-part', partTable !== undefined && !block.classList.contains('selected'));
            for (const line of block.querySelectorAll('[data-table-row]')) {
                line.classList.toggle('selected', partTable !== undefined && rowsByTable.get(partTable).has(Number(line.dataset.tableRow)));
            }
        }

        const cards = [...itemsPanel.querySelectorAll('.text-item')];
        const cardRefs = card => [card.dataset.ownerRef, card.dataset.itemRef, ...JSON.parse(card.dataset.sourceRefs || '[]')].filter(Boolean);
        const indices = new Set();
        const matchedTables = new Set();
        for (const card of cards) {
            const refs = cardRefs(card);
            const wholeMatch = refs.some(ref => whole.has(ref) || whole.has(splitCellRef(ref)?.table));
            const cellMatch = refs.find(ref => cells.has(ref));
            if (wholeMatch || cellMatch) {
                indices.add(card.dataset.sourceIndex);
            }
            if (cellMatch) {
                matchedTables.add(splitCellRef(cellMatch).table);
            }
        }
        // 셀 단위 항목이 없는 보기(레이아웃 등)에서는 인용한 셀의 좌표로 영역을 따로 그린다.
        // 셀 좌표가 없으면 인용한 표의 영역 전체를 대신 강조한다.
        overlay.querySelectorAll('.focus-box').forEach(element => element.remove());
        for (const tableRef of rowsByTable.keys()) {
            if (matchedTables.has(tableRef) || drawCitedCells(tableRef, cellRefs)) {
                continue;
            }
            for (const card of cards) {
                if (cardRefs(card).includes(tableRef)) {
                    indices.add(card.dataset.sourceIndex);
                }
            }
        }
        for (const element of root.querySelectorAll('[data-source-index]')) {
            element.classList.toggle('selected', indices.has(element.dataset.sourceIndex));
        }
        markAnswerCells(references, answerText);

        // 강조한 블록·표 행 줄 가운데 문서 순서로 처음 나오는 것.
        const firstShown = readingContent.querySelector('[data-table-row].answer-value') ||
            readingContent.querySelector('.reading-block.selected, [data-table-row].selected');
        if (firstShown) {
            scrollWithinPanel(readingContent, firstShown);
        }
        const scrollToBox = () => {
            const box = overlay.querySelector('.answer-cell') || overlay.querySelector('.source-box.selected');
            if (box) {
                scrollWithinPanel(imageViewport, box);
            }
        };
        if (imagePanel.hidden) {
            raster.addEventListener('load', scrollToBox, {once: true});
        } else {
            scrollToBox();
        }
        return firstShown !== null || indices.size > 0 || overlay.querySelector('.focus-box') !== null;
    }

    // 실제 문서 참조로 보기만 바꾸고 연결된 셀 또는 여러 줄을 함께 강조한다.
    function showRelatedItems(reference, mode) {
        previewMode.value = mode;
        renderPageItems();
        const cards = [...itemsPanel.querySelectorAll('.text-item')].filter(card =>
            mode === 'selected' ? card.dataset.ownerRef === reference : card.dataset.itemRef === reference);
        const indices = new Set(cards.map(card => card.dataset.sourceIndex));
        for (const element of root.querySelectorAll('[data-source-index]')) {
            element.classList.toggle('selected', indices.has(element.dataset.sourceIndex));
        }
        if (cards.length) {
            scrollWithinPanel(itemsPanel, cards[0]);
        }
        const box = [...overlay.children].find(element => indices.has(element.dataset.sourceIndex));
        if (box) {
            scrollWithinPanel(imageViewport, box);
        }
    }

    // 저장된 소속 참조가 있는 경우에만 셀/문단과 선택 줄 사이의 이동 버튼을 만든다.
    function appendRelationButtons(card, entry, payload, mode) {
        if (entry.ownerRef) {
            const cell = entry.ownerRef.includes('/data/table_cells/');
            const button = document.createElement('button');
            button.type = 'button';
            button.className = 'related-structure';
            button.textContent = cell ? '소속 셀 보기' : '소속 문단/제목 보기';
            button.onclick = () => showRelatedItems(entry.ownerRef, cell ? 'table' : 'layout');
            card.append(button);
        }
        if (mode !== 'selected') {
            const count = payload.recognition?.selected_lines.filter(line => line.item_ref === entry.self_ref).length || 0;
            if (count) {
                const button = document.createElement('button');
                button.type = 'button';
                button.className = 'related-lines';
                button.textContent = `연결된 텍스트 줄 ${count}개 보기`;
                button.onclick = () => showRelatedItems(entry.self_ref, 'selected');
                card.append(button);
            }
        }
    }

    // 현재 페이지의 기존 원래/선택 줄만 강조하며 원본 이미지와 본문·확대는 다시 요청하지 않는다.
    function focusEvidenceLines(ownerRef, mode, ids) {
        previewMode.value = mode;
        renderPageItems();
        highlightReadingSource(ownerRef);
        const wanted = new Set(ids);
        const cards = [...itemsPanel.querySelectorAll('.text-item')].filter(card => wanted.has(card.dataset.itemRef));
        const indices = new Set(cards.map(card => card.dataset.sourceIndex));
        for (const element of root.querySelectorAll('[data-source-index]')) {
            element.classList.toggle('selected', indices.has(element.dataset.sourceIndex));
        }
        const box = [...overlay.querySelectorAll('.source-box')].find(element => indices.has(element.dataset.sourceIndex));
        if (box) {
            scrollWithinPanel(imageViewport, box);
        }
    }

    // 브라우저 전체 위치를 바꾸지 않고 선택 항목이 가려진 패널만 스크롤한다.
    function scrollWithinPanel(panel, element) {
        const target = element.getBoundingClientRect();
        const bounds = panel.getBoundingClientRect();

        if (target.top < bounds.top || target.bottom > bounds.bottom) {
            panel.scrollTop += target.top - bounds.top - (panel.clientHeight - target.height) / 2;
        }
        if (target.left < bounds.left || target.right > bounds.right) {
            panel.scrollLeft += target.left - bounds.left - (panel.clientWidth - target.width) / 2;
        }
    }

    // 유한한 실제 출처 좌표를 페이지 범위로 잘라 SVG 영역으로 그린다.
    function appendSourceBox(source, index, size) {
        const box = source.bbox;
        const values = [box?.l, box?.r, box?.t, box?.b, size?.width, size?.height];

        if (!values.every(Number.isFinite) || size.width <= 0 || size.height <= 0 || !['TOPLEFT', 'BOTTOMLEFT'].includes(box.coord_origin)) {
            return;
        }

        const left = Math.max(0, Math.min(size.width, box.l));
        const right = Math.max(left, Math.min(size.width, box.r));
        const top = Math.min(size.height, Math.max(0, box.coord_origin === 'BOTTOMLEFT' ? size.height - box.t : box.t));
        const bottom = Math.max(top, Math.min(size.height, box.coord_origin === 'BOTTOMLEFT' ? size.height - box.b : box.b));
        const rectangle = document.createElementNS('http://www.w3.org/2000/svg', source.polygon ? 'polygon' : 'rect');
        if (source.polygon) {
            rectangle.setAttribute('points', source.polygon.map(([x, y]) =>
                `${Math.max(0, Math.min(size.width, x))},${Math.max(0, Math.min(size.height, y))}`).join(' '));
        } else {
            rectangle.setAttribute('x', left);
            rectangle.setAttribute('y', top);
            rectangle.setAttribute('width', right - left);
            rectangle.setAttribute('height', Math.max(1, bottom - top));
        }
        rectangle.setAttribute('class', 'source-box');
        rectangle.setAttribute('tabindex', '0');
        rectangle.setAttribute('role', 'button');
        rectangle.setAttribute('aria-label', `출처 영역 ${index + 1}`);
        rectangle.dataset.sourceIndex = index;
        // 포인터와 키보드 모두 같은 본문/영역 강조 동작을 사용한다.
        rectangle.addEventListener('click', () => selectSource(index));
        rectangle.addEventListener('keydown', event => {
            if (['Enter', ' '].includes(event.key)) {
                event.preventDefault();
                selectSource(index);
            }
        });
        overlay.append(rectangle);
    }

    // 문서 body와 group의 참조 순서를 따르고 연결되지 않은 항목도 마지막에 보존한다.
    function documentItemsInOrder(documentData) {
        const entries = [...(documentData.texts || []), ...(documentData.tables || []), ...(documentData.pictures || [])];
        const byRef = new Map([...entries, ...(documentData.groups || [])].map(item => [item.self_ref, item]));
        const primary = new Set(entries.map(item => item.self_ref));
        const seen = new Set();
        const ordered = [];
        const pending = documentData.body ? [documentData.body] : [];
        let examined = 0;
        while (pending.length && examined++ < 10000) {
            const reference = pending.pop();
            const item = reference.cref ? byRef.get(reference.cref) : reference;
            if (!item || seen.has(item.self_ref)) {
                continue;
            }
            seen.add(item.self_ref);
            if (primary.has(item.self_ref)) {
                ordered.push(item);
            }
            pending.push(...[...(item.children || [])].reverse());
        }
        ordered.push(...entries.filter(item => !seen.has(item.self_ref)));
        return ordered;
    }

    // 현재 보기의 항목과 좌표만 갱신하며 페이지 이미지·확대·이미지 스크롤을 유지한다.
    function renderPageItems() {
        const payload = selectedPayload;
        const item = selectedDocument;
        const pageNo = Number(pageSelect.value);
        itemsPanel.replaceChildren();
        overlay.replaceChildren();

        if (!payload || !item) {
            return;
        }

        viewer.classList.toggle('text-only', !pageNo || !/\.(pdf|png|jpe?g)$/i.test(item.filename));
        const size = payload.document.pages?.[pageNo]?.size;
        const mode = previewMode.value;
        const descriptions = {original: '원래 OCR·내장 텍스트의 줄 좌표입니다. 최종 셀 재인식 문구와 다를 수 있습니다.',
            selected: '선택된 문구에 해당하는 실제 줄 좌표입니다. 기록된 위치가 없는 문구는 박스 없이 표시합니다.',
            layout: '제목·본문·표·그림·머리말·꼬리말의 구조 영역입니다. 번호는 저장된 구조 순서이며 실제 읽기 순서는 검토가 필요합니다.',
            paragraph: '문서 구조가 정한 문단과 읽기 순서입니다.',
            table: '표 셀 전체의 경계·행·열입니다. 빈 셀도 구조에 포함됩니다.', image: '원본 이미지만 표시합니다.'};
        modeDescription.textContent = descriptions[mode];
        if (payload.unlocated_review?.omitted_items) {
            modeDescription.textContent += ` · 문서 전체 ${payload.unlocated_review.omitted_items}개 항목은 근거 대조가 생략됐습니다.`;
        }
        const allItems = previewEntries(payload, pageNo, mode);
        let shown = 0;
        const renderedSources = [];

        for (const entry of allItems) {
            const source = entry.prov?.find(value => value.page_no === pageNo);

            if (pageNo ? (!source && !entry.unlocatedGlobal) : entry.prov?.length) {
                continue;
            }

            if (shown >= 5000) {
                break;
            }

            const index = shown++;
            const card = document.createElement('article');
            card.className = 'text-item';
            card.dataset.sourceIndex = index;
            card.dataset.itemRef = entry.self_ref;
            card.dataset.sourceRefs = JSON.stringify(entry.source_refs || [entry.self_ref]);
            if (entry.ownerRef) {
                card.dataset.ownerRef = entry.ownerRef;
            }
            const label = document.createElement('button');
            label.type = 'button';
            const recognition = entry.recognition || payload.ocr?.items?.find(value => value.ref === entry.self_ref);
            const confidence = recognition?.confidence;
            const heading = document.createElement('div');
            heading.className = 'item-heading';
            const kind = document.createElement('span');
            kind.className = 'item-kind';
            kind.textContent = `#${index + 1} · ${itemLabels[entry.label] || '추출 항목'}${entry.cellInfo ? ` · ${entry.cellInfo}` : ''}`;
            const score = document.createElement('span');
            score.className = 'confidence';
            // 내장 텍스트에는 OCR 점수를 만들지 않고 추출 방식을 구분해 표시한다.
            if (recognition?.source === 'native_text') {
                score.textContent = '내장 텍스트(OCR 미사용)';
                score.classList.add('native-text');
            } else if (Number.isFinite(confidence)) {
                score.textContent = recognition.selection_reason === 'independent_spacing_consensus' ?
                    `OCR 신뢰도 ${(confidence * 100).toFixed(1)}% · 공백 별도 확인` :
                    `OCR 신뢰도 ${(confidence * 100).toFixed(1)}%`;
            } else {
                score.textContent = 'OCR 신뢰도 없음';
            }
            heading.append(kind, score);
            card.append(heading);
            if (recognition?.geometry_source) {
                const origin = document.createElement('p');
                origin.className = 'origin-note';
                const geometry = {ocr_detector: 'OCR 검출 다각형', ink_projection: '재인식 입력의 글자 영역',
                    native_text: 'PDF 내장 텍스트 위치', legacy_bbox: '이전 결과의 사각형 좌표', recognition_crop: '기존 검출 영역의 재인식'};
                origin.textContent = geometry[recognition.geometry_source] || '기록된 텍스트 위치';
                card.append(origin);
            }
            const pageName = pageLabel(selectedPayload, pageNo);
            label.textContent = source?.bbox ? `${pageName} · 원본 위치` :
                (source ? `${pageName} · 줄 위치 없음` : '페이지 출처 없음');
            label.disabled = !source?.bbox;
            // 카드에서도 원본 이미지의 해당 출처 영역을 선택할 수 있다.
            label.onclick = () => selectSource(index);
            card.append(label);
            appendRelationButtons(card, entry, payload, mode);

            if (entry.data) {
                appendReadingTable(card, entry);
            } else {
                const text = document.createElement('p');
                text.className = 'item-text';
                text.textContent = entry.label === 'table_cell' && !entry.text ? '(빈 셀 또는 인식 결과 없음)' : entry.text ?? '';
                card.append(text);
                const spacingChoice = payload.structure?.word_spacing?.choices.find(choice => choice.previous_line.id === entry.self_ref);
                if (spacingChoice) {
                    const beforeSpacing = document.createElement('p');
                    beforeSpacing.className = 'original-text';
                    beforeSpacing.textContent = `공백 보완 전: ${spacingChoice.previous_line.text} · 글자·기존 공백·좌표는 유지했습니다.`;
                    card.append(beforeSpacing);
                }
                if (recognition?.original_text !== undefined && recognition.original_text !== null) {
                    const original = document.createElement('p');
                    original.className = 'original-text';
                    original.textContent = `재인식 전: ${recognition.original_text || '(인식 없음)'} · 원래 신뢰도 ${Number.isFinite(recognition.original_confidence) ? `${(recognition.original_confidence * 100).toFixed(1)}%` : '기록 없음'}`;
                    card.append(original);
                }
            }

            itemsPanel.append(card);

            if (source?.bbox && size) {
                appendSourceBox(source, index, size);
                if (mode === 'layout') {
                    overlay.lastElementChild.dataset.kind = entry.label;
                    const caption = document.createElementNS('http://www.w3.org/2000/svg', 'text');
                    const box = source.bbox;
                    caption.setAttribute('x', Math.max(0, box.l));
                    caption.setAttribute('y', Math.max(10, box.coord_origin === 'BOTTOMLEFT' ? size.height - box.t : box.t));
                    caption.setAttribute('class', 'layout-label');
                    caption.textContent = `${index + 1} · ${itemLabels[entry.label] || entry.label}`;
                    overlay.append(caption);
                }
            }
            renderedSources.push({source, card, ref: entry.self_ref, ownerRef: entry.ownerRef});
        }


        previewStatus.textContent = mode === 'image' ? '원본 보기 · 좌표를 표시하지 않습니다.' :
            (shown ? `추출 항목 ${shown}개${shown === 5000 ? ' · 표시 상한에 도달했습니다.' : ''}` : '이 페이지에 추출 항목이 없습니다.');

        if (!pageNo || !/\.(pdf|png|jpe?g)$/i.test(item.filename)) {
            previewStatus.textContent += ' 원본 이미지와 페이지 좌표가 없는 문서입니다.';
        }
    }

    // 페이지 변경 때만 인증 PNG를 불러오고 늦게 도착한 이전 페이지 응답은 버린다.
    async function renderSelectedPage() {
        const version = ++previewVersion;
        updatePageButtons();
        const item = selectedDocument;
        const pageNo = Number(pageSelect.value);
        const size = selectedPayload?.document.pages?.[pageNo]?.size;
        imagePanel.hidden = true;
        raster.removeAttribute('src');
        imageViewport.scrollTop = 0;
        imageViewport.scrollLeft = 0;
        itemsPanel.scrollTop = 0;
        readingContent.scrollTop = 0;
        if (imageUrl) {
            URL.revokeObjectURL(imageUrl);
            imageUrl = null;
        }
        renderPageItems();
        renderReadingContent();
        if (!item || !size || !/\.(pdf|png|jpe?g)$/i.test(item.filename)) {
            return;
        }

        try {
            const response = await call(`${apiBase}/documents/${item.id}/pages/${pageNo}/preview`);
            const blob = await response.blob();

            if (version !== previewVersion) {
                return;
            }

            imageUrl = URL.createObjectURL(blob);
            raster.src = imageUrl;
            raster.alt = `${item.filename} 원본 ${pageNo}페이지`;
            overlay.setAttribute('viewBox', `0 0 ${size.width} ${size.height}`);
            imagePanel.hidden = false;
        } catch (error) {
            if (version === previewVersion) {
                viewer.classList.add('text-only');
                previewStatus.textContent += ` · 이미지 미리보기 실패: ${explainError(error)}`;
            }
        }
    }

    // 이전·다음 버튼을 지금 쪽 위치에 맞춰 켜고 끈다(첫 쪽에서는 이전, 끝 쪽에서는 다음을 끈다).
    function updatePageButtons() {
        previousPage.disabled = pageSelect.selectedIndex <= 0;
        nextPage.disabled = pageSelect.selectedIndex < 0 || pageSelect.selectedIndex >= pageSelect.options.length - 1;
    }

    // 쪽 목록에서 step만큼 앞뒤 쪽으로 옮긴다. 목록 끝을 넘으면 옮기지 않는다.
    function movePage(step) {
        const target = pageSelect.selectedIndex + step;
        if (target < 0 || target >= pageSelect.options.length) {
            return;
        }
        pageSelect.selectedIndex = target;
        renderSelectedPage();
    }

    // 페이지 선택을 바꾸면 현재 선택에 속한 데이터만 다시 표시한다.
    pageSelect.addEventListener('change', renderSelectedPage);
    previousPage.addEventListener('click', () => movePage(-1));
    nextPage.addEventListener('click', () => movePage(1));
    // 보기 전환은 같은 이미지와 저장된 JSON을 재사용한다.
    previewMode.addEventListener('change', renderPageItems);

    // 이미지 렌더가 실패해도 같은 페이지를 직접 재조회할 수 있다.
    byId('preview-retry').addEventListener('click', renderSelectedPage);

    // 확대할 때 이미지와 SVG를 같은 비율로 늘리고 패널 안에서 스크롤한다.
    zoomSelect.addEventListener('change', () => {
        imagePanel.style.width = `${Number(zoomSelect.value)}%`;
    });

    // 현재 표시 중인 문서와 결과(검수 회귀 검사에서 합성 결과를 다시 넣을 때 쓴다).
    function current() {
        return {document: selectedDocument, payload: selectedPayload};
    }

    // 지정한 페이지로 옮긴다(채팅 인용에서 열 때). 없는 페이지면 그대로 둔다.
    function showPage(pageNo) {
        const option = [...pageSelect.options].find(item => Number(item.value) === Number(pageNo));
        if (option && pageSelect.value !== option.value) {
            pageSelect.value = option.value;
            renderSelectedPage();
        }
    }

    const handle = {showPreview, clearPreview, current, showPage, selectSource, focusReferences, appendReadingTable, preview, viewer, readingContent};
    // 브라우저 회귀 검사가 합성 결과로 보기 동작을 확인할 수 있게 루트 요소에 붙인다(비밀 값 없음).
    root.folqenaViewer = handle;
    return handle;
}
