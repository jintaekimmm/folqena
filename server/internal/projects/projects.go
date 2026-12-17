package projects

import (
	"context"
	"strings"
	"time"

	"github.com/google/uuid"

	"folqena/server/internal/audit"
	"folqena/server/internal/database/sqlcgen"
)

const (
	DefaultIcon  = "folder"
	DefaultColor = "indigo"
)

// Icons와 Colors는 화면(frontend/src/components/ProjectIcon.tsx)이 그릴 수 있는 이름이다.
var (
	Icons = []string{
		"folder", "book", "briefcase", "building", "scale", "chart",
		"shield", "flask", "cube", "people", "globe", "megaphone",
	}
	Colors = []string{"slate", "blue", "indigo", "violet", "rose", "orange", "emerald", "teal"}
)

// Appearance는 프로젝트의 이름·설명·아이콘·색이다.
type Appearance struct {
	Name        string
	Description string
	Icon        string
	Color       string
}

// Changes는 바꿀 항목이다. nil인 항목은 그대로 둔다.
type Changes struct {
	Name        *string
	Description *string
	Icon        *string
	Color       *string
}

// Summary는 프로젝트와 사용자의 역할·즐겨찾기, 문서·구성원 수다. 문서 수는 삭제하지 않은 문서만 센다.
type Summary struct {
	Project       sqlcgen.Project
	Role          Role
	Pinned        bool
	DocumentCount int64
	MemberCount   int64
}

// List는 사용자가 볼 수 있는 프로젝트를 이름순으로 읽는다. 보관한 프로젝트도 포함한다.
func (s *Service) List(ctx context.Context, user sqlcgen.User) ([]Summary, error) {
	return s.summaries(ctx, user.ID, user.IsSystemAdmin, nil)
}

// Summary는 권한을 확인한 프로젝트 하나를 읽는다.
func (s *Service) Summary(ctx context.Context, access Access) (Summary, error) {
	found, err := s.summaries(ctx, access.UserID, true, &access.ProjectID)
	if err != nil {
		return Summary{}, err
	}
	if len(found) == 0 {
		return Summary{}, ErrNotFound
	}

	found[0].Role = access.Role

	return found[0], nil
}

// summaries는 프로젝트 요약을 읽는다. includeAll이면 구성원이 아닌 프로젝트도 admin 역할로 읽는다.
func (s *Service) summaries(ctx context.Context, userID uuid.UUID, includeAll bool, projectID *uuid.UUID) ([]Summary, error) {
	var rows []sqlcgen.ListProjectsRow
	err := s.store.Read(ctx, func(ctx context.Context, queries *sqlcgen.Queries) (err error) {
		rows, err = queries.ListProjects(ctx, sqlcgen.ListProjectsParams{
			UserID: userID, IncludeAll: includeAll, ProjectID: projectID,
		})
		return err
	})
	if err != nil {
		return nil, err
	}

	summaries := make([]Summary, 0, len(rows))
	for _, row := range rows {
		role, _ := effectiveRole(includeAll, row.MemberRole)
		summaries = append(summaries, Summary{
			Project:       row.Project,
			Role:          role,
			Pinned:        row.Pinned,
			DocumentCount: row.DocumentCount,
			MemberCount:   row.MemberCount,
		})
	}

	return summaries, nil
}

// Create는 프로젝트를 만들고 만든 사용자를 admin 구성원으로 더한다.
func (s *Service) Create(ctx context.Context, actorID uuid.UUID, appearance Appearance) (Access, error) {
	projectID := uuid.New()
	name := strings.TrimSpace(appearance.Name)
	now := time.Now().UTC()
	err := s.store.Write(ctx, func(ctx context.Context, queries *sqlcgen.Queries) error {
		err := queries.InsertProject(ctx, sqlcgen.InsertProjectParams{
			ID:          projectID,
			Name:        name,
			Description: strings.TrimSpace(appearance.Description),
			Icon:        appearance.Icon,
			Color:       appearance.Color,
			Now:         now,
		})
		if err != nil {
			return err
		}
		_, err = queries.InsertProjectMember(ctx, sqlcgen.InsertProjectMemberParams{
			ProjectID: projectID, UserID: actorID, Role: string(Admin), Now: now,
		})
		if err != nil {
			return err
		}

		return audit.Record(ctx, queries, audit.Event{
			Action: "project.created", ActorUserID: &actorID, ProjectID: &projectID, Detail: audit.Detail{"name": name},
		})
	})

	return Access{ProjectID: projectID, UserID: actorID, Role: Admin}, err
}

// Update는 보낸 항목만 바꾼다. 감사 기록에는 바뀐 항목 이름과 새 이름을 남긴다.
func (s *Service) Update(ctx context.Context, access Access, changes Changes) error {
	return s.store.Write(ctx, func(ctx context.Context, queries *sqlcgen.Queries) error {
		project, err := lockProject(ctx, queries, access.ProjectID)
		if err != nil {
			return err
		}

		changed := applyChanges(&project, changes)
		err = queries.UpdateProject(ctx, sqlcgen.UpdateProjectParams{
			ID:          project.ID,
			Name:        project.Name,
			Description: project.Description,
			Icon:        project.Icon,
			Color:       project.Color,
			Now:         time.Now().UTC(),
		})
		if err != nil {
			return err
		}

		return audit.Record(ctx, queries, audit.Event{
			Action: "project.updated", ActorUserID: &access.UserID, ProjectID: &access.ProjectID,
			Detail: audit.Detail{"name": project.Name, "fields": changed},
		})
	})
}

// applyChanges는 보낸 항목을 프로젝트에 덮어쓰고 값이 달라진 항목 이름을 돌려준다.
func applyChanges(project *sqlcgen.Project, changes Changes) []string {
	changed := []string{}
	for _, field := range []struct {
		name    string
		current *string
		next    *string
	}{
		{"name", &project.Name, changes.Name},
		{"description", &project.Description, changes.Description},
		{"icon", &project.Icon, changes.Icon},
		{"color", &project.Color, changes.Color},
	} {
		if field.next == nil {
			continue
		}
		if next := strings.TrimSpace(*field.next); next != *field.current {
			*field.current = next
			changed = append(changed, field.name)
		}
	}

	return changed
}

// SetArchived는 프로젝트를 보관하거나 보관을 푼다. 이미 그 상태면 바꾸지 않는다.
func (s *Service) SetArchived(ctx context.Context, access Access, archived bool) error {
	return s.store.Write(ctx, func(ctx context.Context, queries *sqlcgen.Queries) error {
		project, err := lockProject(ctx, queries, access.ProjectID)
		if err != nil {
			return err
		}
		if (project.ArchivedAt != nil) == archived {
			return nil
		}

		now := time.Now().UTC()
		action := "project.unarchived"
		var archivedAt *time.Time
		if archived {
			action = "project.archived"
			archivedAt = &now
		}
		err = queries.SetProjectArchived(ctx, sqlcgen.SetProjectArchivedParams{ID: project.ID, ArchivedAt: archivedAt, Now: now})
		if err != nil {
			return err
		}

		return audit.Record(ctx, queries, audit.Event{Action: action, ActorUserID: &access.UserID, ProjectID: &project.ID})
	})
}

// Delete는 프로젝트를 되돌릴 수 없게 삭제한다. confirmName이 프로젝트 이름과 정확히 같아야 한다.
//
// 처리 중인 문서는 취소하고 문서에는 삭제 표시를 하며, 대화·즐겨찾기·구성원은 지우고 API 키는 폐기한다. 원본·
// 결과 파일·색인·문서 행은 worker가 유예 시간 뒤 지운다(src/worker/project_purge.py). 사용량 기록은 남긴다.
func (s *Service) Delete(ctx context.Context, actorID, projectID uuid.UUID, confirmName string) error {
	return s.store.Write(ctx, func(ctx context.Context, queries *sqlcgen.Queries) error {
		project, err := lockProject(ctx, queries, projectID)
		if err != nil {
			return err
		}
		if project.Name != confirmName {
			return ErrNameMismatch
		}

		now := time.Now().UTC()
		steps := []func() error{
			func() error {
				return queries.MarkProjectDeleted(ctx, sqlcgen.MarkProjectDeletedParams{ID: projectID, Now: now})
			},
			func() error {
				return queries.CancelProjectDocuments(ctx, sqlcgen.CancelProjectDocumentsParams{ProjectID: projectID, Now: now})
			},
			func() error {
				return queries.MarkProjectDocumentsDeleted(ctx, sqlcgen.MarkProjectDocumentsDeletedParams{ProjectID: projectID, Now: now})
			},
			func() error { return queries.DeleteProjectConversations(ctx, projectID) },
			func() error { return queries.DeleteProjectPins(ctx, projectID) },
			func() error { return queries.DeleteProjectMembers(ctx, projectID) },
			func() error {
				return queries.RevokeProjectAPIKeys(ctx, sqlcgen.RevokeProjectAPIKeysParams{ProjectID: projectID, Now: now})
			},
		}
		for _, step := range steps {
			if err := step(); err != nil {
				return err
			}
		}

		return audit.Record(ctx, queries, audit.Event{
			Action: "project.deleted", ActorUserID: &actorID, ProjectID: &projectID, Detail: audit.Detail{"name": project.Name},
		})
	})
}

// SetPinned는 사용자의 즐겨찾기에 프로젝트를 고정하거나 뺀다. 이미 그 상태면 바꾸지 않는다.
func (s *Service) SetPinned(ctx context.Context, access Access, pinned bool) error {
	return s.store.Read(ctx, func(ctx context.Context, queries *sqlcgen.Queries) error {
		if pinned {
			return queries.PinProject(ctx, sqlcgen.PinProjectParams{
				UserID: access.UserID, ProjectID: access.ProjectID, Now: time.Now().UTC(),
			})
		}

		return queries.UnpinProject(ctx, sqlcgen.UnpinProjectParams{UserID: access.UserID, ProjectID: access.ProjectID})
	})
}
