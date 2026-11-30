#!/bin/bash
set -euo pipefail

# 이미 초기화한 클러스터에 저장소의 역할 정의(roles.yml)만 다시 적용한다.
# 역할 설정 전체를 파일 내용으로 바꾸며, 사용자·역할 연결·인증 설정은 건드리지 않는다.
# 관리자 인증서로 실행하는 명시적 배포 단계다.
admin_dir=/run/search-admin

exec /usr/share/opensearch/plugins/opensearch-security/tools/securityadmin.sh \
  -h "${OPENSEARCH_HOST:?}" -p "${OPENSEARCH_PORT:?}" -cn folqena-search \
  -cacert "$admin_dir/ca.pem" -cert "$admin_dir/admin.pem" -key "$admin_dir/admin-key.pem" \
  -f /security-config/roles.yml -t roles
