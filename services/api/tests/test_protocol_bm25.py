"""Verify inverted-index BM25Okapi produces identical scores/rankings to rank_bm25.BM25Okapi."""

import pytest
from rank_bm25 import BM25Okapi

from app.services.protocol_retrieval import BM25_PARAMETERS, _InvertedBM25Okapi, _rank
from app.services import protocol_sufficiency as suff


def test_inverted_bm25_exact_parity_with_rank_bm25():
    corpus = [
        ["5g", "charging", "architecture", "ts", "32.240", "chf"],
        ["pdu", "session", "establishment", "smf", "amf", "ts", "23.502"],
        ["npcf_smpolicycontrol_create", "http", "post", "201", "location", "ts", "29.512"],
        ["5g", "data", "connectivity", "charging", "smf", "chf", "ts", "32.255"],
        ["network", "slicing", "s-nssai", "ts", "23.501"],
        [],
    ]
    chunk_ids = [f"chunk-{i}" for i in range(len(corpus))]
    ref = BM25Okapi(corpus, **BM25_PARAMETERS)
    inv = _InvertedBM25Okapi(corpus, **BM25_PARAMETERS)

    queries = [
        ["5g", "charging", "architecture"],
        ["5g", "5g", "chf"],
        ["nonexistent_token"],
        ["ts", "29.512"],
        [],
    ]
    for tokens in queries:
        expected = _rank(((cid, float(score)) for cid, score in zip(chunk_ids, ref.get_scores(tokens))), 4)
        actual = inv.score_top(tokens, chunk_ids, 4)
        assert [cid for cid, _ in actual] == [cid for cid, _ in expected]
        for (_, a_score), (_, e_score) in zip(actual, expected):
            assert a_score == pytest.approx(e_score, rel=1e-12, abs=1e-12)

    # Scoped subset parity
    allowed = {0, 3, 4}
    positions = sorted(allowed)
    tokens = ["5g", "charging"]
    expected_scoped = _rank(
        ((chunk_ids[pos], float(score)) for pos, score in zip(positions, ref.get_batch_scores(tokens, positions))),
        3,
    )
    actual_scoped = inv.score_top(tokens, chunk_ids, 3, allowed_positions=allowed)
    assert [cid for cid, _ in actual_scoped] == [cid for cid, _ in expected_scoped]
    for (_, a_score), (_, e_score) in zip(actual_scoped, expected_scoped):
        assert a_score == pytest.approx(e_score, rel=1e-12, abs=1e-12)


def test_same_series_high_confidence_skips_sufficiency_review():
    same_series_ev = [
        {"chunk_id": "a", "metadata": {"spec": "3GPP TS 32.240"}},
        {"chunk_id": "b", "metadata": {"spec": "3GPP TS 32.255"}},
        {"chunk_id": "c", "metadata": {"spec": "3GPP TS 32.290"}},
    ]
    cross_series_ev = [
        {"chunk_id": "a", "metadata": {"spec": "3GPP TS 23.502"}},
        {"chunk_id": "b", "metadata": {"spec": "3GPP TS 29.512"}},
    ]
    assert suff.needs_sufficiency_review([{"chunk_id": "a", "score": 0.92}], same_series_ev) == "sufficient"
    assert suff.needs_sufficiency_review([{"chunk_id": "a", "score": 0.78}], same_series_ev) == "review"
    assert suff.needs_sufficiency_review([{"chunk_id": "a", "score": 0.92}], cross_series_ev) == "review"
