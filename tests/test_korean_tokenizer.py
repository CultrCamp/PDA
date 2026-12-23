import re
from statistics import mean

import pytest

from pda_memory import KoreanAwareTokenizer, TokenizeConfig


def test_hangul_nfd_matches_nfc() -> None:
    tokenizer = KoreanAwareTokenizer()
    doc = tokenizer.tokenize_document("  한글 \t ABC É ", "")
    assert doc.normalized_text == "한글 abc É"
    assert tokenizer.score_in_memory(tokenizer.parse_query("한글"), doc) > 0


@pytest.mark.parametrize(
    ("text", "stem"),
    [
        ("데이터베이스에서", "데이터베이스"),
        ("서버가", "서버"),
        ("검색합니다", "검색"),
        ("설정을", "설정"),
        ("집에서", "집"),
        ("앱이", "앱"),
        ("키를", "키"),
        ("가", "가"),
    ],
)
def test_korean_suffixes_preserve_short_stems(text: str, stem: str) -> None:
    assert stem in KoreanAwareTokenizer().tokenize(text)


def test_short_surface_forms_and_configured_minimum() -> None:
    tokenizer = KoreanAwareTokenizer()
    assert tokenizer.tokenize("집 서버 의미") == ("집", "서버", "의미")
    assert tokenizer.tokenize("앱이") == ("앱", "앱이")
    configured = KoreanAwareTokenizer(TokenizeConfig(min_stem_hangul_len=2))
    assert configured.tokenize("집에서") == ("집에서", "집에", "에서")


@pytest.mark.parametrize(
    ("compound", "query"),
    [
        ("데이터베이스백업", "데이터베이스 백업"),
        ("권한검증", "권한 검증"),
        ("하이브리드검색", "하이브리드 검색"),
    ],
)
def test_unspaced_compound_matches_spaced_query(compound: str, query: str) -> None:
    tokenizer = KoreanAwareTokenizer()
    doc = tokenizer.tokenize_document(compound, "")
    parsed = tokenizer.parse_query(query)
    assert compound in doc.title_lexemes
    assert tokenizer.score_in_memory(parsed, doc) == 6.0


def test_weighted_fields_and_compound_query() -> None:
    tokenizer = KoreanAwareTokenizer()
    doc = tokenizer.tokenize_document("권한검증", "본문", ("태그",))
    assert doc.weighted_fts_input == {
        "A": "권한검증 권한 한검 검증",
        "B": "태그",
        "C": "본문",
    }
    query = tokenizer.parse_query("권한검증 확인")
    assert query.primary_stems == ("권한검증", "확인")
    assert query.compound_bigrams == {"권한검증": ("권한", "한검", "검증")}
    assert query.tsquery_expr == "(권한검증 | (권한 & 한검 & 검증)) | 확인"
    assert tokenizer.score_in_memory(query, doc) == 3.0
    assert (
        tokenizer.score_in_memory(query, tokenizer.tokenize_document("권한", "")) == 0.0
    )


def test_technical_tokens_and_subsegments() -> None:
    tokenizer = KoreanAwareTokenizer()
    terms = tokenizer.tokenize(
        "PostgreSQL 16.4 v16.4 pgvector HNSW 설정 "
        "192.168.0.10:5432 docker-compose.yml FR-14 api/v1 0017_sql"
    )
    assert set(terms) >= {
        "postgresql",
        "16.4",
        "v16.4",
        "pgvector",
        "hnsw",
        "설정",
        "192.168.0.10:5432",
        "docker-compose.yml",
        "fr-14",
        "api/v1",
        "0017_sql",
        "192",
        "168",
        "0",
        "10",
        "5432",
        "docker",
        "compose",
        "yml",
        "fr",
        "14",
        "api",
        "v1",
        "0017",
        "sql",
    }
    assert terms == tuple(dict.fromkeys(terms))


def test_query_syntax_is_generated_only_from_safe_lexemes() -> None:
    tokenizer = KoreanAwareTokenizer()
    assert (
        tokenizer.build_simple_tsquery(r"foo & bar | !baz (test):* 'quote' \ <-> >")
        == "foo | bar | baz | test | quote"
    )
    assert tokenizer.build_simple_tsquery("  \t ") == ""
    assert tokenizer.build_simple_tsquery(r"&|!():*'\<>") == ""
    assert not re.search(
        r"[:*'\\<>!]", tokenizer.build_simple_tsquery("192.168.0.10:5432")
    )
    limited = KoreanAwareTokenizer(TokenizeConfig(max_query_terms=2))
    assert limited.build_simple_tsquery("foo bar foo baz") == "foo | bar"
    single_term = KoreanAwareTokenizer(TokenizeConfig(max_query_terms=1))
    assert (
        single_term.build_simple_tsquery("192.168.0.10:5432")
        == "(192 & 168 & 0 & 10 & 5432)"
    )


def test_korean_retrieval_gold_set() -> None:
    tokenizer = KoreanAwareTokenizer()
    corpus = [
        ("postgres", "PostgreSQL 16.4 설정", "DB 서버 설치와 포트 설정"),
        ("pgvector", "pgvector HNSW 인덱스", "벡터 검색 설정과 튜닝"),
        ("backup", "데이터베이스백업", "매일 스냅샷을 저장합니다"),
        ("restore", "데이터베이스 복구", "백업 스냅샷에서 복원"),
        ("auth", "권한검증", "API 인증 및 접근 제어"),
        ("hybrid", "하이브리드검색", "FTS 및 벡터 순위 결합"),
        ("compose", "docker-compose.yml", "컨테이너 서비스 배포"),
        ("port", "DB 접속 192.168.0.10:5432", "PostgreSQL 방화벽 포트"),
        ("requirements", "FR-14 구현", "에이전트 작업 요구사항"),
        ("api", "api/v1 경로", "앱이 요청하는 API 주소"),
        ("migration", "0017_sql 마이그레이션", "PostgreSQL 스키마 변경"),
        ("encryption", "암호화 키 교체", "서버 재시작과 복구 절차"),
    ]
    queries = [
        ("PostgreSQL 16.4", "postgres"),
        ("pgvector HNSW", "pgvector"),
        ("데이터베이스 백업", "backup"),
        ("데이터베이스 복구", "restore"),
        ("권한 검증", "auth"),
        ("하이브리드 검색", "hybrid"),
        ("compose yml", "compose"),
        ("192.168.0.10:5432", "port"),
        ("FR-14", "requirements"),
        ("api/v1", "api"),
        ("0017 SQL", "migration"),
        ("암호화 키를 교체", "encryption"),
    ]
    docs = {
        key: tokenizer.tokenize_document(title, body) for key, title, body in corpus
    }
    ranks = []
    for text, relevant in queries:
        query = tokenizer.parse_query(text)
        scores = {
            key: tokenizer.score_in_memory(query, doc) for key, doc in docs.items()
        }
        ranked = sorted(
            (key for key in scores if scores[key] > 0),
            key=scores.__getitem__,
            reverse=True,
        )
        ranks.append(ranked.index(relevant) + 1 if relevant in ranked else 0)

    recall_at_3 = mean(0 < rank <= 3 for rank in ranks)
    mrr = mean(1 / rank if rank else 0 for rank in ranks)
    assert recall_at_3 >= 0.90
    assert mrr >= 0.80
