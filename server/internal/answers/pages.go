package answers

import (
	"context"
	"slices"

	"github.com/google/uuid"

	"folqena/server/internal/preview"
)

// maxPageImages는 답변 한 번에 함께 보내는 쪽 그림 수다. 평가(결정 0127)와 같은 값이다.
const maxPageImages = 3

// page는 그림으로 보낼 원본의 한 쪽이다. resultKey는 출처 문단을 만든 분석 결과다.
type page struct {
	documentID uuid.UUID
	number     int
	resultKey  string
}

// choosePages는 출처에 나온 순서대로 중복 없이 최대 세 쪽을 고른다. 그림으로 그릴 수 없는 형식은 건너뛴다.
func choosePages(sources []Source) []page {
	var chosen []page
	for _, source := range sources {
		if !preview.Supports(source.Passage.Filename) {
			continue
		}
		for _, number := range source.Passage.PageNos {
			candidate := page{documentID: source.Passage.DocumentID, number: number, resultKey: source.Passage.ResultKey}
			if len(chosen) < maxPageImages && !slices.Contains(chosen, candidate) {
				chosen = append(chosen, candidate)
			}
		}
	}

	return chosen
}

// drawPages는 출처의 원본 쪽을 PNG로 그린다. 그리지 못한 쪽은 기록하고 빼며, 요청이 취소되면 오류를 돌려준다.
func (s *Service) drawPages(ctx context.Context, projectID uuid.UUID, sources []Source) ([][]byte, error) {
	var images [][]byte
	for _, page := range choosePages(sources) {
		picture, err := s.drawPage(ctx, projectID, page)
		if ctx.Err() != nil {
			return nil, ctx.Err()
		}
		if err != nil {
			s.logger.Failure("ANSWER_PAGE_IMAGE_FAILED", err, "document_id", page.documentID, "page", page.number)
			continue
		}
		images = append(images, picture)
	}

	return images, nil
}

// drawPage는 문서가 아직 이 프로젝트에 있고 출처를 찾은 분석 결과 그대로인지 확인한 뒤 원본의 한 쪽을 그린다.
func (s *Service) drawPage(ctx context.Context, projectID uuid.UUID, page page) ([]byte, error) {
	document, err := s.documents.Find(ctx, projectID, page.documentID)
	if err != nil {
		return nil, err
	}
	if document.ResultKey == nil || *document.ResultKey != page.resultKey {
		return nil, errDocumentChanged
	}

	var picture []byte
	err = s.documents.ReadOriginal(ctx, document, func(content []byte) (err error) {
		picture, err = s.pages.ModelPage(ctx, content, page.number)
		return err
	})

	return picture, err
}
