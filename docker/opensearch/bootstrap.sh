#!/bin/bash
set -euo pipefail

# 관리자 인증서로 지정한 서버에 접속해 최초 보안 설정만 적용한다.
search_url="https://${OPENSEARCH_HOST:?}:${OPENSEARCH_PORT:?}"
admin_dir=/run/search-admin
status=000

for attempt in $(seq 1 60); do
  status=$(curl --silent --output /tmp/search-security-health.json --write-out '%{http_code}' \
    --connect-timeout 2 --max-time 5 \
    --cacert "$admin_dir/ca.pem" --cert "$admin_dir/admin.pem" \
    --key "$admin_dir/admin-key.pem" "$search_url/_plugins/_security/api/securityconfig") || status=000

  if [ "$status" = 200 ]; then
    echo 'OpenSearch security already initialized; preserving existing configuration.'
    exit 0
  elif [ "$status" = 500 ] || [ "$status" = 503 ]; then
    # 보안 인덱스가 없는 최초 설치만 허용한다. 기존 인덱스가 있으면 설정을 덮어쓰지 않는다.
    index_status=$(curl --silent --head --output /dev/null --write-out '%{http_code}' \
      --connect-timeout 2 --max-time 5 \
      --cacert "$admin_dir/ca.pem" --cert "$admin_dir/admin.pem" \
      --key "$admin_dir/admin-key.pem" "$search_url/.opendistro_security") || index_status=000

    if [ "$index_status" = 404 ]; then
      break
    fi

    echo "Existing/unavailable OpenSearch security index preserved: HTTP $index_status" >&2
    exit 1
  elif [ "$status" != 000 ]; then
    echo "OpenSearch security initialization refused: HTTP $status" >&2
    exit 1
  fi

  sleep 2
done

if [ "$status" != 500 ] && [ "$status" != 503 ]; then
  echo 'OpenSearch did not reach the uninitialized security state within the time limit.' >&2
  exit 1
fi

exec /usr/share/opensearch/plugins/opensearch-security/tools/securityadmin.sh \
  -h "$OPENSEARCH_HOST" -p "$OPENSEARCH_PORT" -cn folqena-search \
  -cacert "$admin_dir/ca.pem" -cert "$admin_dir/admin.pem" -key "$admin_dir/admin-key.pem" \
  -cd /security-config
