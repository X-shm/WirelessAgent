import json
import unittest
from unittest.mock import Mock

import httpx

from services.api.app.services import protocol_index, protocol_retrieval as retrieval
from services.api.app.services.protocol_scope import (
    ProtocolScopeUnavailable, format_scope_unavailable, mentioned_protocol_specs, requested_protocol_scope,
)


class ProtocolScopeTests(unittest.TestCase):
    def test_explicit_and_incidental_mentions(self):
        cases = [
            ("Explain network slicing in TS 23.501.", []),
            ("Does TS 23.501 only describe slicing?", []),
            ("Explain clause 4.2.2 of TS 29.512.", []),
            ("Explain TS 29.512 4.2.2.", []),
            ("Explain slicing using only 3GPP TS 23.501.", [("23.501", None, None)]),
            ("Use TS 23.501 only.", [("23.501", None, None)]),
            ("只用 TS 23.501 和 TS 23.502", [("23.501", None, None), ("23.502", None, None)]),
            ("Use only TS 29.512 and TS 23.501 19.9.0.", [("29.512", None, None), ("23.501", None, "19.9.0")]),
            ("只用 TS 29.512 的 Rel-17 v17.6.0", [("29.512", 17, "17.6.0")]),
            ("Use TS 29.512 (Release 17, v17.6.0) only.", [("29.512", 17, "17.6.0")]),
            ("Compare TS 29.512 v17.6.0 and v19.7.0.", [("29.512", None, "17.6.0"), ("29.512", None, "19.7.0")]),
            ("Compare TS 29.512 v17.6.0 with 99.9.9.", [("29.512", None, "17.6.0"), ("29.512", None, "99.9.9")]),
            ("Use only TS 29.512 19.7.0.", [("29.512", None, "19.7.0")]),
            ("Use TS 29.512 19.7.0 only.", [("29.512", None, "19.7.0")]),
            ("Compare Release 17 and Release 19 of TS 29.512.", [("29.512", 17, None), ("29.512", 19, None)]),
            ("Use only Rel-19 for TS 29.512.", [("29.512", 19, None)]),
            ("Use only Release 19.", [(None, 19, None)]),
        ]
        for question, expected in cases:
            with self.subTest(question=question):
                self.assertEqual(requested_protocol_scope(question), [
                    {"spec": f"3GPP TS {spec}" if spec else None, "release": release, "version": version}
                    for spec, release, version in expected
                ])

    def test_explicit_exclusions_are_not_includes(self):
        excluded = {"spec": "3GPP TS 29.512", "release": None, "version": "19.7.0", "exclude": True}
        included = {"spec": "3GPP TS 29.512", "release": None, "version": None}
        self.assertEqual(requested_protocol_scope("Do not use TS 29.512 v19.7.0."), [excluded])
        self.assertEqual(requested_protocol_scope("Use only TS 29.512, not TS 29.512 v19.7.0."), [included, excluded])
        self.assertEqual(requested_protocol_scope("Exclude Rel-19 of TS 29.512."), [
            {"spec": "3GPP TS 29.512", "release": 19, "version": None, "exclude": True},
        ])
        self.assertEqual(requested_protocol_scope("Do not use Release 19."), [
            {"spec": None, "release": 19, "version": None, "exclude": True},
        ])


class ProtocolRetrievalTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ids = [f"chunk-{number:02}" for number in range(60)]
        self.documents = [f"Passage {number}" for number in range(60)]
        self.documents[49] = "The scope of the procedure"
        self.metadata = {"document_id": "TS29512-V19.7.0", "clause": "1"}
        self.metadatas = [self.metadata] * len(self.ids)
        self.collection = Mock(metadata={"vector_manifest_sha256": "fixture-digest"})
        self.collection.count.return_value = len(self.ids)

        def get(*, ids=None, limit=None, offset=0, include):
            del include
            ids = ids if ids is not None else self.ids[offset:offset + limit]
            return {"ids": ids, "documents": [self.documents[self.ids.index(row)] for row in ids],
                    "metadatas": [self.metadatas[self.ids.index(row)] for row in ids]}

        self.collection.get.side_effect = get
        dense_positions = [49, *range(49)]
        self.collection.query.return_value = {
            "ids": [[self.ids[position] for position in dense_positions]],
            "documents": [[self.documents[position] for position in dense_positions]],
            "metadatas": [[self.metadata] * len(dense_positions)],
            "distances": [[rank / 100 for rank in range(len(dense_positions))]],
        }
        self.retriever = retrieval.ProtocolRetriever(self.collection)
        self.rerank_request = None

    def respond(self, request, *, duplicate=False, query="scope"):
        body = json.loads(request.content)
        if str(request.url) == protocol_index.EMBEDDINGS_URL:
            self.assertEqual(body["input"], [query])
            return httpx.Response(200, json={"model": protocol_index.MODEL, "data": [
                {"index": 0, "embedding": [1.0] + [0.0] * (protocol_index.DIMENSION - 1)},
            ]})
        self.assertEqual(str(request.url), retrieval.RERANK_URL)
        self.rerank_request = body
        results = [{"index": rank, "relevance_score": rank / 100} for rank in range(len(body["input"]["documents"]))]
        if duplicate:
            results[-1]["index"] = results[0]["index"]
        return httpx.Response(200, json={"output": {"results": results}})

    async def test_pipeline_limits_fusion_and_evidence_identity(self):
        document_id = self.metadata["document_id"]
        async with httpx.AsyncClient(transport=httpx.MockTransport(self.respond)) as http:
            result = await self.retriever.search("scope", http, "test-key", document_id=document_id)

        self.assertEqual(self.collection.get.call_args_list[0].kwargs,
                         {"limit": 512, "offset": 0, "include": ["documents", "metadatas"]})
        self.assertEqual([len(call.kwargs["ids"]) for call in self.collection.get.call_args_list[1:]], [25, 5])
        self.assertEqual(self.collection.query.call_args.kwargs["n_results"], 50)
        self.assertEqual(self.collection.query.call_args.kwargs["where"], {"document_id": document_id})
        self.assertEqual({stage: len(rows) for stage, rows in result["trace"].items()}, {
            "dense": 50, "bm25": 50, "rrf": 25, "rerank": 25,
        })
        trace = result["trace"]
        self.assertEqual(trace["bm25"][0]["chunk_id"], "chunk-49")
        self.assertEqual(trace["rrf"][0], {"chunk_id": "chunk-49", "rank": 1, "score": 2 / 61})
        self.assertEqual(self.rerank_request, {
            "model": retrieval.RERANK_MODEL,
            "input": {"query": "scope", "documents": [self.documents[self.ids.index(row["chunk_id"])] for row in trace["rrf"]]},
            "parameters": {"top_n": 25, "return_documents": False},
        })
        fused_ids = [row["chunk_id"] for row in trace["rrf"]]
        self.assertEqual([row["chunk_id"] for row in result["evidence"]], fused_ids[::-1][:5])
        self.assertEqual(result["evidence"][0]["metadata"], self.metadata)

    async def test_duplicate_rerank_indices_fail_instead_of_returning_evidence(self):
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: self.respond(request, duplicate=True))) as http:
            with self.assertRaises(retrieval.ProtocolRerankError) as failure:
                await self.retriever.search("scope", http, "test-key")
        self.assertIn("duplicate candidate index", str(failure.exception.__cause__))
        self.assertEqual(len(failure.exception.result["trace"]["rrf"]), 25)
        self.assertEqual(failure.exception.result["evidence"], [])

    async def test_section_path_enriches_search_but_preserves_original_evidence(self):
        self.documents[49] = "1. POST /sm-policies"
        self.metadatas[49] = {**self.metadata, "section_path": "Scope > Association establishment"}
        retriever = retrieval.ProtocolRetriever(self.collection)

        def rank_first_highest(request):
            response = self.respond(request)
            if str(request.url) != retrieval.RERANK_URL:
                return response
            body = response.json()
            body["output"]["results"][0]["relevance_score"] = 1.0
            return httpx.Response(200, json=body)

        async with httpx.AsyncClient(transport=httpx.MockTransport(rank_first_highest)) as http:
            result = await retriever.search("scope", http, "test-key")

        self.assertEqual(result["trace"]["bm25"][0]["chunk_id"], "chunk-49")
        self.assertEqual(self.rerank_request["input"]["documents"][0],
                         "Scope > Association establishment\n1. POST /sm-policies")
        self.assertEqual(result["evidence"][0]["chunk_id"], "chunk-49")
        self.assertEqual(result["evidence"][0]["text"], "1. POST /sm-policies")

    def use_multiple_protocols(self):
        for index, (spec, release, version, document_id) in enumerate((
            ("3GPP TS 29.512", 17, "17.6.0", "TS29512-V17.6.0"),
            ("3GPP TS 29.512", 19, "19.7.0", "TS29512-V19.7.0"),
            ("3GPP TS 23.501", 19, "19.9.0", "TS23501-V19.9.0"),
        )):
            self.metadatas[index * 20:(index + 1) * 20] = [
                {"spec": spec, "release": release, "version": version, "document_id": document_id}
            ] * 20
        self.retriever = retrieval.ProtocolRetriever(self.collection)

    async def test_explicit_documents_filter_dense_and_bm25_before_fusion(self):
        self.use_multiple_protocols()
        cases = [
            ("只用 TS 23.501", ["TS23501-V19.9.0"], self.ids[40:]),
            ("Explain TS 29.512 Rel-17.", ["TS29512-V17.6.0"], self.ids[:20]),
            ("Compare TS 29.512 v17.6.0 and v19.7.0.",
             ["TS29512-V17.6.0", "TS29512-V19.7.0"], self.ids[:40]),
            ("Use only TS 29.512, not TS 29.512 v19.7.0.", ["TS29512-V17.6.0"], self.ids[:20]),
            ("Do not use TS 29.512 v19.7.0.", ["TS23501-V19.9.0", "TS29512-V17.6.0"], self.ids[:20] + self.ids[40:]),
        ]
        for query, documents, allowed_chunks in cases:
            with self.subTest(query=query):
                self.collection.query.return_value = {
                    "ids": [allowed_chunks], "distances": [[0.0] * len(allowed_chunks)],
                }
                async with httpx.AsyncClient(transport=httpx.MockTransport(
                    lambda request: self.respond(request, query=query)
                )) as http:
                    result = await self.retriever.search(query, http, "test-key")
                where = documents[0] if len(documents) == 1 else {"$in": documents}
                self.assertEqual(self.collection.query.call_args.kwargs["where"], {"document_id": where})
                for stage in ("dense", "bm25"):
                    self.assertEqual({row["chunk_id"] for row in result["trace"][stage]}, set(allowed_chunks))
                for stage in ("rrf", "rerank"):
                    self.assertTrue({row["chunk_id"] for row in result["trace"][stage]} <= set(allowed_chunks))
                self.assertEqual(len(result["evidence"]), 5)
                self.assertTrue({row["metadata"]["document_id"] for row in result["evidence"]} <= set(documents))

    async def test_one_missing_version_stops_the_entire_comparison_before_embedding(self):
        self.use_multiple_protocols()
        async def step(stage, operation, *, remote=False):
            self.assertFalse(remote)
            self.assertEqual(stage, "scope")
            scope = await operation()
            self.assertEqual(scope["document_ids"], ["TS29512-V17.6.0"])
            self.assertEqual(scope["missing"], [{"spec": "3GPP TS 29.512", "release": None, "version": "99.9.9"}])
            return scope

        async with httpx.AsyncClient(transport=httpx.MockTransport(Mock(side_effect=AssertionError))) as http:
            with self.assertRaises(ProtocolScopeUnavailable):
                await self.retriever.search("Compare TS 29.512 v17.6.0 with 99.9.9.", http, "test-key", step=step)
        self.collection.query.assert_not_called()

    async def test_empty_included_scope_does_not_fall_back_after_exclusion(self):
        self.use_multiple_protocols()
        async with httpx.AsyncClient(transport=httpx.MockTransport(Mock(side_effect=AssertionError))) as http:
            with self.assertRaises(ProtocolScopeUnavailable):
                await self.retriever.search("Use only TS 23.501, not TS 23.501.", http, "test-key")
        self.collection.query.assert_not_called()

    def test_mentioned_protocol_specs_excludes_negated_specs(self):
        self.assertEqual(mentioned_protocol_specs("Explain network slicing in 3GPP TS 23.501."), ["3GPP TS 23.501"])
        self.assertEqual(mentioned_protocol_specs("Explain TS 23.501, not TS 38.300."), ["3GPP TS 23.501"])
        self.assertEqual(mentioned_protocol_specs("Explain TS 23.501, excluding TS 23.502 and TS 29.502."), ["3GPP TS 23.501"])
        self.assertEqual(mentioned_protocol_specs("Exclude Release 18 of TS 23.502."), [])
        self.assertEqual(mentioned_protocol_specs("How does charging work in 5G?"), [])

    async def test_soft_mentioned_spec_promotes_primary_evidence_into_top_5(self):
        self.use_multiple_protocols()
        other_ids = self.ids[:20]
        target_ids = self.ids[40:60]
        fused_pool = other_ids[:15] + target_ids[:10]
        self.collection.query.return_value = {
            "ids": [fused_pool + self.ids[20:45]],
            "distances": [[rank / 100 for rank in range(50)]],
        }

        def rerank_with_ts23501_at_rank_6(request):
            body = json.loads(request.content)
            if str(request.url) == protocol_index.EMBEDDINGS_URL:
                return httpx.Response(200, json={"model": protocol_index.MODEL, "data": [
                    {"index": 0, "embedding": [1.0] + [0.0] * (protocol_index.DIMENSION - 1)},
                ]})
            docs = body["input"]["documents"]
            fused_ids = [self.ids[self.documents.index(doc)] for doc in docs]
            priority_scores = {
                other_ids[0]: 0.98, target_ids[0]: 0.86, other_ids[1]: 0.82, other_ids[2]: 0.80,
                target_ids[1]: 0.78, target_ids[2]: 0.77, other_ids[3]: 0.76, target_ids[3]: 0.75,
            }
            results = [
                {"index": idx, "relevance_score": priority_scores.get(cid, 0.1 + idx * 0.001)}
                for idx, cid in enumerate(fused_ids)
            ]
            return httpx.Response(200, json={"output": {"results": results}})

        async with httpx.AsyncClient(transport=httpx.MockTransport(rerank_with_ts23501_at_rank_6)) as http:
            result = await self.retriever.search("Explain network slicing in 3GPP TS 23.501.", http, "test-key")

        self.assertIsNone(self.collection.query.call_args.kwargs["where"])
        self.assertEqual(result["preferred_specs"], ["3GPP TS 23.501"])
        self.assertEqual(
            [row["chunk_id"] for row in result["evidence"]],
            [target_ids[0], target_ids[1], target_ids[2], target_ids[3], other_ids[0]],
        )

    async def test_same_spec_version_comparison_pairs_clauses_and_pulls_next_page_continuation(self):
        self.use_multiple_protocols()
        r17_base = {"spec": "3GPP TS 29.512", "release": 17, "version": "17.6.0", "document_id": "TS29512-V17.6.0"}
        r19_base = {"spec": "3GPP TS 29.512", "release": 19, "version": "19.7.0", "document_id": "TS29512-V19.7.0"}
        self.metadatas[0] = {**r17_base, "clause": "A.2", "pdf_page_start": 206, "pdf_page_end": 241}
        self.metadatas[1] = {**r17_base, "clause": "A.2", "pdf_page_start": 206, "pdf_page_end": 241}
        self.metadatas[2] = {**r17_base, "clause": "4.2.2.5", "pdf_page_start": 35, "pdf_page_end": 35}
        self.metadatas[3] = {**r17_base, "clause": "4.2.2.6", "pdf_page_start": 35, "pdf_page_end": 36}
        self.metadatas[20] = {**r19_base, "clause": "A.2", "pdf_page_start": 262, "pdf_page_end": 262}
        self.metadatas[21] = {**r19_base, "clause": "A.2", "pdf_page_start": 263, "pdf_page_end": 263}
        self.metadatas[22] = {**r19_base, "clause": "4.2.2.5", "pdf_page_start": 39, "pdf_page_end": 39}
        self.metadatas[23] = {**r19_base, "clause": "4.2.2.6", "pdf_page_start": 40, "pdf_page_end": 40}
        self.retriever = retrieval.ProtocolRetriever(self.collection)

        candidate_pool = ["chunk-00", "chunk-20", "chunk-23", "chunk-22"] + self.ids[4:20] + self.ids[24:40]
        self.collection.query.return_value = {
            "ids": [candidate_pool],
            "distances": [[rank / 100 for rank in range(len(candidate_pool))]],
        }

        def rerank_asymmetric(request):
            body = json.loads(request.content)
            if str(request.url) == protocol_index.EMBEDDINGS_URL:
                return httpx.Response(200, json={"model": protocol_index.MODEL, "data": [
                    {"index": 0, "embedding": [1.0] + [0.0] * (protocol_index.DIMENSION - 1)},
                ]})
            docs = body["input"]["documents"]
            fused_ids = [self.ids[self.documents.index(doc)] for doc in docs]
            scores = {"chunk-00": 0.90, "chunk-20": 0.85, "chunk-23": 0.80, "chunk-22": 0.75}
            results = [
                {"index": idx, "relevance_score": scores.get(cid, 0.1 + idx * 0.001)}
                for idx, cid in enumerate(fused_ids)
            ]
            return httpx.Response(200, json={"output": {"results": results}})

        query = "Compare TS 29.512 v17.6.0 and v19.7.0 for Npcf_SMPolicyControl_Create."
        async with httpx.AsyncClient(transport=httpx.MockTransport(rerank_asymmetric)) as http:
            result = await self.retriever.search(query, http, "test-key")

        self.assertEqual(
            [row["chunk_id"] for row in result["evidence"]],
            ["chunk-00", "chunk-20", "chunk-21", "chunk-03", "chunk-23", "chunk-02", "chunk-22"],
        )

    async def test_top_chunk_at_clause_position_one_prepends_opening_chunk(self):
        self.use_multiple_protocols()
        base_meta = {"spec": "3GPP TS 23.502", "release": 19, "version": "19.9.0", "document_id": "TS23502-V19.9.0"}
        self.metadatas[40] = {**base_meta, "clause": "4.3.2.2.1", "content_type": "prose", "pdf_page_start": 130, "pdf_page_end": 132}
        self.metadatas[41] = {**base_meta, "clause": "4.3.2.2.1", "content_type": "prose", "pdf_page_start": 132, "pdf_page_end": 133}
        self.metadatas[42] = {**base_meta, "clause": "4.3.2.1", "content_type": "prose", "pdf_page_start": 129, "pdf_page_end": 129}
        self.metadatas[43] = {**base_meta, "clause": "4.3.2.1", "content_type": "prose", "pdf_page_start": 130, "pdf_page_end": 130}
        self.metadatas[44] = {**base_meta, "clause": "4.3.2.2.1", "content_type": "normative_requirement", "pdf_page_start": 135, "pdf_page_end": 135}
        self.retriever = retrieval.ProtocolRetriever(self.collection)

        pool = ["chunk-41", "chunk-42", "chunk-43", "chunk-44", "chunk-00"] + [c for c in self.ids if c not in {"chunk-40", "chunk-41", "chunk-42", "chunk-43", "chunk-44", "chunk-00"}][:45]
        self.collection.query.return_value = {"ids": [pool], "distances": [[i / 100 for i in range(len(pool))]]}

        def rerank_q4(request):
            body = json.loads(request.content)
            if str(request.url) == protocol_index.EMBEDDINGS_URL:
                return httpx.Response(200, json={"model": protocol_index.MODEL, "data": [
                    {"index": 0, "embedding": [1.0] + [0.0] * (protocol_index.DIMENSION - 1)},
                ]})
            docs = body["input"]["documents"]
            fused_ids = [self.ids[self.documents.index(doc)] for doc in docs]
            scores = {"chunk-41": 0.95, "chunk-42": 0.90, "chunk-43": 0.88, "chunk-44": 0.85, "chunk-00": 0.87}
            results = [{"index": i, "relevance_score": scores.get(cid, 0.1 + i * 0.001)} for i, cid in enumerate(fused_ids)]
            return httpx.Response(200, json={"output": {"results": results}})

        async with httpx.AsyncClient(transport=httpx.MockTransport(rerank_q4)) as http:
            result = await self.retriever.search("Explain PDU session establishment in 3GPP TS 23.502.", http, "test-key")

        self.assertEqual(
            [row["chunk_id"] for row in result["evidence"]],
            ["chunk-40", "chunk-41", "chunk-42", "chunk-43", "chunk-44"],
        )

    async def test_broad_overview_query_injects_architecture_candidates_into_rrf(self):
        self.documents[59] = "5G common charging architecture and framework overview."
        self.metadatas[59] = {
            "document_id": "TS32240-V19.5.0", "spec": "3GPP TS 32.240", "release": 19,
            "version": "19.5.0", "clause": "4", "content_type": "architecture",
        }
        self.retriever = retrieval.ProtocolRetriever(self.collection)
        self.collection.query.return_value = {
            "ids": [self.ids[:50]], "distances": [[i / 100 for i in range(50)]],
        }

        def rerank_boost_arch(request):
            body = json.loads(request.content)
            if str(request.url) == protocol_index.EMBEDDINGS_URL:
                return httpx.Response(200, json={"model": protocol_index.MODEL, "data": [
                    {"index": 0, "embedding": [1.0] + [0.0] * (protocol_index.DIMENSION - 1)},
                ]})
            docs = body["input"]["documents"]
            results = [
                {"index": i, "relevance_score": 0.99 if "charging architecture" in doc else 0.1 + i * 0.001}
                for i, doc in enumerate(docs)
            ]
            return httpx.Response(200, json={"output": {"results": results}})

        async with httpx.AsyncClient(transport=httpx.MockTransport(rerank_boost_arch)) as http:
            result = await self.retriever.search("How does charging work in 5G?", http, "test-key")

        self.assertEqual(len(result["trace"]["rrf"]), 25)
        self.assertIn("chunk-59", [row["chunk_id"] for row in result["trace"]["rrf"]])
        self.assertEqual(result["evidence"][0]["chunk_id"], "chunk-59")

    async def test_heading_only_chunk_expands_to_body_and_seq_sorts_numerically(self):
        # Verify :prose:001 sorts before :normative_requirement:002 on the same page,
        # and a heading-only chunk expands to its following body chunk.
        self.ids[0] = "TS32255:R19:V19.7.0:Chunk:5.1:prose:001"
        self.ids[1] = "TS32255:R19:V19.7.0:Chunk:5.1:normative_requirement:002"
        self.documents[0] = "5.1   5G data connectivity charging principles"
        self.documents[1] = "The SMF embeds the CTF and sends Charging Data Request to the CHF."
        meta = {
            "document_id": "TS32255-V19.7.0", "spec": "3GPP TS 32.255", "release": 19,
            "version": "19.7.0", "clause": "5.1", "pdf_page_start": 27, "pdf_page_end": 27,
            "section_path": "5 Charging > 5.1 5G data connectivity charging principles",
        }
        self.metadatas[0] = meta
        self.metadatas[1] = meta
        self.retriever = retrieval.ProtocolRetriever(self.collection)
        self.assertEqual(
            self.retriever.clause_chunks[("TS32255-V19.7.0", "5.1")],
            [self.ids[0], self.ids[1]],
        )
        # If rerank picks the heading-only chunk #0, _select_evidence replaces it with body chunk #1.
        selected = self.retriever._select_evidence([(self.ids[0], 0.99), (self.ids[2], 0.5)], [])
        self.assertEqual(selected[0], self.ids[1])

    async def test_clause_2_references_are_demoted_unless_explicitly_requested(self):
        self.metadatas[0] = {**self.metadata, "clause": "2"}
        self.metadatas[1] = {**self.metadata, "clause": "5.1"}
        self.retriever = retrieval.ProtocolRetriever(self.collection)
        ranking = [(self.ids[0], 0.99), (self.ids[1], 0.80)]
        self.assertEqual(self.retriever._select_evidence(ranking, [], limit=1), [self.ids[1]])
        self.assertEqual(self.retriever._select_evidence(ranking, [], limit=1, allow_references=True), [self.ids[0]])

    async def test_out_of_index_spec_and_missing_version_report_available_versions(self):
        self.use_multiple_protocols()
        captured = []

        async def record_scope(stage, operation, *, remote=False):
            value = await operation()
            captured.append((stage, value))
            return value

        async with httpx.AsyncClient(transport=httpx.MockTransport(Mock(side_effect=AssertionError))) as http:
            with self.assertRaises(ProtocolScopeUnavailable):
                await self.retriever.search("Explain RRC reconfiguration in TS 38.331.", http, "test-key", step=record_scope)
        stage, scope = captured[-1]
        self.assertEqual(stage, "scope")
        self.assertEqual(scope["available_versions"], {"3GPP TS 38.331": []})
        msg = format_scope_unavailable(scope)
        self.assertIn("3GPP TS 38.331", msg)
        self.assertIn("没有 3GPP TS 38.331 的可用版本", msg)

        captured.clear()
        async with httpx.AsyncClient(transport=httpx.MockTransport(Mock(side_effect=AssertionError))) as http:
            with self.assertRaises(ProtocolScopeUnavailable):
                await self.retriever.search("Compare TS 29.512 v17.6.0 with v18.5.0.", http, "test-key", step=record_scope)
        stage, scope = captured[-1]
        self.assertEqual(scope["available_versions"], {"3GPP TS 29.512": ["Rel-17 v17.6.0", "Rel-19 v19.7.0"]})
        msg = format_scope_unavailable(scope)
        self.assertIn("3GPP TS 29.512 v18.5.0", msg)
        self.assertIn("Rel-17 v17.6.0", msg)
        self.assertIn("Rel-19 v19.7.0", msg)
