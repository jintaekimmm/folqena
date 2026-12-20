package answermodels

import (
	"context"
	_ "embed"
	"errors"
	"net/http"
	"strings"

	"github.com/google/uuid"

	"folqena/server/internal/database/sqlcgen"
	"folqena/server/internal/gateway"
	"folqena/server/internal/refusal"
)

const (
	// digitsInImage는 digits.png에 적힌 숫자다.
	digitsInImage = "4827"
	// imageTestMaxTokens는 답하기 전에 생각을 쓰는 모델도 숫자까지 적을 수 있는 길이다.
	imageTestMaxTokens = 256
)

var (
	// digitsImage는 흰 바탕에 숫자 네 자리를 적은 PNG다.
	//
	//go:embed digits.png
	digitsImage []byte

	errNoModelForImages = refusal.New(http.StatusConflict, "ANSWER_MODEL_NOT_CONFIGURED")
	errImagesNotRead    = refusal.New(http.StatusUnprocessableEntity, "ANSWER_MODEL_CANNOT_READ_IMAGES")
)

// testNewImages는 페이지 이미지를 새로 켜거나 모델이 달라질 때만 그 모델로 그림 시험을 한다.
func (s *Service) testNewImages(ctx context.Context, requestID, projectID uuid.UUID, modelID *uuid.UUID) error {
	var current Choice
	var wanted string
	err := s.store.Read(ctx, func(ctx context.Context, queries *sqlcgen.Queries) error {
		system, err := s.system(ctx, queries)
		if err != nil {
			return err
		}
		if current, err = choose(ctx, queries, system, projectID); err != nil {
			return err
		}
		wanted = system.Model
		if modelID != nil {
			entry, err := findCatalogModel(ctx, queries, *modelID)
			wanted = entry.GatewayName
			return err
		}
		return nil
	})
	if err != nil {
		return err
	}
	if current.PageImages && current.Model == wanted {
		return nil
	}
	if s.client == nil || wanted == "" {
		return errNoModelForImages
	}

	return s.testImages(ctx, requestID, wanted)
}

// testImages는 숫자를 적은 그림을 보내 모델이 그 숫자를 읽는지 확인한다.
// 그림을 거절하는 모델과, 그림을 무시하고 답하는 모델을 모두 걸러낸다.
func (s *Service) testImages(ctx context.Context, requestID uuid.UUID, gatewayName string) error {
	reply, err := s.client.Chat(ctx, gateway.Request{
		RequestID: requestID, Model: gatewayName, MaxTokens: imageTestMaxTokens,
		Messages: []gateway.Message{{
			Role: "user", Content: "Read the number in the image. Reply with the digits only.", Images: [][]byte{digitsImage},
		}},
	})
	var unavailable *gateway.UnavailableError
	if errors.As(err, &unavailable) {
		if unavailable.Reason == gateway.RequestRejected {
			return errImagesNotRead
		}
		return testFailures[unavailable.Reason]
	}
	if err != nil {
		return errTestFailed
	}
	if !strings.Contains(reply.Content, digitsInImage) {
		return errImagesNotRead
	}

	return nil
}
