"""
검색 인덱스·임베딩 모델·색인 세대를 준비하는 명시적 배포 명령이다.

worker가 쓰는 색인 정의(domain.search.chunk_index)를 그대로 쓴다.
worker나 HTTP 서버는 이 명령을 실행하지 않는다.
"""
