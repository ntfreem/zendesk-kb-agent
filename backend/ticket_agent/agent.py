"""Ticket analysis agent: one account of the full ticket -> summary + KB-backed suggested solution."""
import asyncio
import json
import logging
import time
import uuid
from urllib.parse import urlparse

from . import account, guard, highlights, model_format, onchain, prompts
from .samples import SAMPLE_KB
from .config import AgentConfig
from .kb import GROUP_LABELS, KB_DRAFT_GROUPS, KnowledgeBase
from .v2kb import V2KnowledgeBase
from .llm import Claude, LLMError
from .store import RunStore
from .thread import chunk_thread, normalize_comments, thread_text, ticket_details

NEEDS_REVIEW = "Needs agent review"
logger = logging.getLogger("ticket_agent")


class TicketAnalysisAgent:
    def __init__(self, config: AgentConfig):
        self.config = config
        # KB_RETRIEVAL_BACKEND=v2: knowledge comes from Gridscan API Agent V2; otherwise the direct search.
        self.kb = V2KnowledgeBase(config) if config.kb_backend == "v2" else KnowledgeBase(config)
        self.runs: RunStore | None = None

    async def initialize(self) -> None:
        await self.kb.init()
        self.runs = RunStore(self.kb.pool, self.config.runs_table)
        await self.runs.init()

    async def close(self) -> None:
        await self.kb.close()

    def _model(self, requested: str | None) -> str:
        model = requested or self.config.default_model
        if model not in self.config.allowed_models:
            raise ValueError(f"Unsupported model {model!r}; allowed: {', '.join(self.config.allowed_models)}")
        return model

    @staticmethod
    def _ticket(request: dict) -> dict:
        ticket = dict(request.get("ticket") or {})
        if not ticket.get("comments") and not ticket.get("description") and request.get("query"):
            ticket = {"subject": ticket.get("subject") or "", "requester_id": "customer",
                      "comments": [{"id": 1, "author_id": "customer", "public": True, "body": request["query"]}]}
        return ticket

    async def build_understanding(self, llm: Claude, model: str, ticket: dict, chunk_chars: int) -> tuple:
        comments = normalize_comments(ticket)
        full = thread_text(comments)
        chunks = [{"refs": [c["ref"] for c in comments], "text": full}] if len(full) <= chunk_chars \
            else chunk_thread(comments, chunk_chars)
        carried, passes = None, []
        valid = {c["ref"] for c in comments}
        for k, chunk in enumerate(chunks, 1):
            note = prompts.FIRST_CHUNK_NOTE if len(chunks) == 1 else prompts.CHUNK_NOTE.format(k=k, n=len(chunks))
            system = prompts.UNDERSTANDING_SYSTEM.replace("{chunk_note}", note)
            user = prompts.understanding_user(ticket.get("subject"), ticket.get("status"),
                                              model_format.from_account(account.model_view(carried))
                                              if carried is not None else None,
                                              chunk["text"],
                                              ticket_details(ticket))
            started = time.monotonic()
            out = await llm.complete(model, system, user, model_format.OUTPUT_SCHEMA)
            # Spec 069: the model's classified list becomes the account structure; then it is checked and completed
            # in code, and after a later chunk nothing carried is lost by accident.
            data, conversion = model_format.to_account(out["data"])
            # Claim identity: carried claims are continued, changed or restored by id, never by shared comment.
            data, chunk_changes = account.preserve(carried, data, valid)
            conversion += [r for r in chunk_changes if r["outcome"] == "unknown_claim"]
            chunk_changes = [r for r in chunk_changes if r["outcome"] != "unknown_claim"]
            carried, checks = account.check(data, comments, full)
            checks["conversion"] = conversion
            passes.append({"chunk": k, "of": len(chunks), "refs": chunk["refs"], "chars": len(chunk["text"]),
                           "system": system, "user": user, "output": out["data"], "checks": checks,
                           "chunk_changes": chunk_changes, "usage": out["usage"],
                           "ms": int((time.monotonic() - started) * 1000)})
        if carried is None:
            carried, _ = account.check({}, comments, full)
        carried["account_checks"] = {**passes[-1]["checks"],
                                     "conversion": [{**r, "chunk": p["chunk"]} for p in passes
                                                    for r in p["checks"]["conversion"]],
                                     "chunks": [r for p in passes for r in p["chunk_changes"]]} if passes \
            else {}
        return carried, passes, full, comments

    @staticmethod
    def kb_query(understanding: dict) -> str:
        query = (understanding.get("kb_search_query") or "").strip() or understanding["current_issue"]["text"]
        return " ".join(query.split()[:80])

    async def summarize(self, llm, model, ticket, understanding, request, chain_task=None,
                        thread: str = "") -> tuple[str, dict]:
        # Spec 069: unverified claims included, labelled by their verification; the code's checks stay in debug.
        summary_input = {"subject": ticket.get("subject"), "status": ticket.get("status"),
                         **({"ticket_details": d} if (d := ticket_details(ticket)) else {}),
                         "ticket_account": account.summary_view(understanding)}
        # The ticket as written, so the summary states its facts first-hand; very long threads rely on the account.
        if thread and len(thread) <= prompts.SUMMARY_THREAD_MAX_CHARS:
            summary_input["ticket_thread"] = thread
        # The summary waits for the live chain lookups so it doesn't call checked facts unchecked.
        chain = await chain_task if chain_task is not None else []
        if chain:
            summary_input["onchain_checks"] = onchain.draft_context(chain)
        if highlights.spam_flag(request):  # flagged as spam: a one-line description only
            system = prompts.SPAM_SUMMARY_SYSTEM
        else:
            system = prompts.SUMMARY_SYSTEM + prompts.summary_length(highlights.SUMMARY_MAX_CHARS) + prompts.settings_prompt(
                request.get("persona"), request.get("bot_name"), request.get("summary_instructions"), "summary")
        user = json.dumps(summary_input, indent=1)
        out = await llm.complete(model, system, user)
        return out["text"], {"input": summary_input, "system": system, "user": user, "usage": out["usage"]}

    async def suggest(self, llm, model, ticket, understanding, evidence, request, comments,
                      chain: list[dict] | None = None) -> tuple[dict, dict]:
        system = prompts.DRAFT_SYSTEM + prompts.settings_prompt(
            request.get("persona"), request.get("bot_name"), request.get("custom_instructions"), "draft")
        draft_input = {
            "subject": ticket.get("subject"),
            # The draft step is unchanged by spec 069: it receives the account's fields in their earlier shape.
            "ticket_account": account.legacy_view(understanding, (
                "current_issue", "unverified", "provided_by_customer", "conflicts", "corrections",
                "key_facts", "resolved_issues")),
            "workspace_knowledge": evidence["knowledge"]["context"],
            "ticket_solutions": evidence["ticket_solutions"]["context"],
            "web_pages": evidence["urls"]["context"],
            "documents": evidence["documents"]["context"],
        }
        if chain:
            draft_input["onchain_checks"] = onchain.draft_context(chain)
        user = json.dumps(draft_input, indent=1)
        prompt = {"system": system, "user": user, "sent": False}
        if not understanding["current_issue"].get("has_open_issue"):
            return {"status": "needs_agent_review", "draft": NEEDS_REVIEW,
                    "reason": "The ticket account has no open issue to solve."}, prompt
        if not any(evidence[g]["entries"] for g in KB_DRAFT_GROUPS):
            return {"status": "needs_agent_review", "draft": NEEDS_REVIEW,
                    "reason": "No knowledge base entry matched the current issue."}, prompt
        out = await llm.complete(model, system, user, prompts.DRAFT_SCHEMA)
        usage = [out["usage"]]
        data = self._normalize(out["data"])
        supplied = guard.supplied_identifiers(comments, understanding)
        found = guard.violations(data["draft"], supplied) if data["status"] == "supported" else []
        check = {"supplied_identifiers": supplied, "first_draft_violations": found, "retried": False,
                 "removed_sentences": []}
        if found:
            check["retried"] = True
            check["retry_system_suffix"] = guard.feedback(found, supplied)
            out = await llm.complete(model, system + check["retry_system_suffix"], user, prompts.DRAFT_SCHEMA)
            usage.append(out["usage"])
            data = self._normalize(out["data"])
            still = guard.violations(data["draft"], supplied) if data["status"] == "supported" else []
            if still:
                check["removed_sentences"] = still
                data["draft"] = guard.strip_violations(data["draft"], still)
                if not data["draft"].strip():  # nothing usable left after removing the re-requests
                    data = {"status": "needs_agent_review", "draft": NEEDS_REVIEW,
                            "reason": "Every sentence of the draft re-requested information the customer "
                                      "already supplied, so it was removed."}
        check["passed"] = not guard.violations(data["draft"], supplied)
        data["id_check"] = {"passed": check["passed"], "retried": check["retried"],
                            "removed": len(check["removed_sentences"])}
        total = {k: sum(u[k] for u in usage) for k in ("input_tokens", "output_tokens")}
        return data, {**prompt, "sent": True, "usage": total, "calls": len(usage), "id_check": check}

    @staticmethod
    def _normalize(data: dict) -> dict:
        def titles(key: str) -> list[str]:
            return [str(t) for t in data.get(key) or [] if isinstance(t, str) and t.strip()][:10]
        matching = titles("tech_notes_matching")
        if data.get("status") != "supported" or not (data.get("draft") or "").strip():
            return {"status": "needs_agent_review", "draft": NEEDS_REVIEW, "reason": data.get("reason") or "",
                    "tech_notes_matching": matching}
        return {"status": "supported", "draft": data["draft"], "reason": data.get("reason") or "",
                "tech_notes_used": titles("tech_notes_used"), "tech_notes_matching": matching}

    async def warnings(self, instance_id: str | None) -> list[dict]:
        """Anything that makes this run differ from real Claude + the user's own ParadeDB KB."""
        out = []
        kb = self.kb
        vec = kb.vector_status
        if getattr(kb, "backend", "") == "v2":
            if kb.v2_error:
                out.append({"code": "knowledge_unavailable", "message": f"Knowledge retrieval: {kb.v2_error}. "
                            "Suggested solutions will be Needs agent review until it works."})
            return out
        if kb.bm25_error or kb.bm25_runtime_error:
            out.append({"code": "bm25_failed", "message": kb.bm25_runtime_error or kb.bm25_error})
        if kb.bm25_mode != "paradedb" and not kb.bm25_error:
            out.append({"code": "bm25_fallback", "message": "Keyword search is using Postgres full-text ranking, "
                        "not ParadeDB BM25 (no bm25 index on knowledge_chunks). Scores differ from BridgeBot."})
        if vec["error"]:
            out.append({"code": "vector_failed", "message": vec["error"]})
        elif not vec["ok"]:
            out.append({"code": "vector_unavailable", "message": "Vector search is unavailable (knowledge_chunks has "
                        "no embedding column); results are keyword-only."})
        elif vec["embedder"] == "not_loaded":
            out.append({"code": "vector_loading", "message": "The embedding model is still loading; this run may "
                        "be keyword-only."})
        if vec["ok"] and not vec["iterative_scan"]:
            out.append({"code": "pgvector_old", "message": f"pgvector {vec['pgvector_version']} is older than 0.8: "
                        "iterative HNSW scans are off, so filtered vector search can return fewer matches."})
        if instance_id and kb.pool is not None and kb.bm25_mode != "unavailable":
            counts = await kb.group_counts(instance_id)
            if not counts["parts"]:
                out.append({"code": "empty_kb", "message": f"Instance '{instance_id}' has no KB entries in this "
                            "database. Every suggested solution will be Needs agent review."})
            elif vec["ok"] and counts["embedded_parts"] < counts["parts"]:
                out.append({"code": "partial_embeddings", "message": f"{counts['parts'] - counts['embedded_parts']} "
                            f"of {counts['parts']} KB parts have no embedding and are found by keyword only."})
            if await kb.count_sources(instance_id, [s["id"] for s in SAMPLE_KB]):
                out.append({"code": "sample_data", "message": f"Instance '{instance_id}' contains the built-in "
                            "sample KB, not your own knowledge base data."})
        # Where the database runs (localhost or remote) isn't a warning: bm25_fallback and the vector
        # codes above already say when search isn't ParadeDB BM25 plus pgvector.
        return out

    def database_info(self) -> dict:
        u = urlparse(self.config.database_url)
        return {"host": u.hostname, "port": u.port, "database": (u.path or "/").lstrip("/"),
                "bm25_mode": self.kb.bm25_mode, "bm25_syntax": self.kb.bm25_variant[1] if
                self.kb.bm25_mode == "paradedb" else None, "pg_search_version": self.kb.pg_search_version,
                "vector_search": self.kb.vector_status["ok"], "vector": self.kb.vector_status,
                "embedder": self.kb.embedder_status}

    async def analyze(self, request: dict) -> dict:
        """Each request is independent. Returns understanding, summary, solution, sources and debug."""
        run_id = str(uuid.uuid4())
        t0 = time.monotonic()
        try:
            model = self._model(request.get("model"))
            instance_id = (request.get("instance_id") or "").strip()
            if not instance_id:
                raise ValueError("instance_id is required")
            ticket = self._ticket(request)
            if not (all_comments := normalize_comments(ticket)):
                raise ValueError("The ticket has no comments, description or query to analyze")
            llm = Claude(request.get("api_key") or self.config.anthropic_api_key, self.config.max_tokens)
            chunk_chars = int(request.get("chunk_chars") or self.config.chunk_chars)
            summary_task = None
            spam = highlights.spam_flag(request)
            # Live chain lookups run while the thread is read; they need only the code's address checks.
            # A ticket flagged as spam gets none.
            chain_task = asyncio.create_task(onchain.lookups(
                self.config.gridscan_agent_url, [] if spam else onchain.addresses_to_check(all_comments),
                self.config.midnight_thaw_url,
                **({"token": self.config.gridscan_agent_token} if self.config.gridscan_agent_token else {})))
            secondfi = None
            try:
                understanding, passes, full, comments = await self.build_understanding(
                    llm, model, ticket, max(2000, chunk_chars))
                t1 = time.monotonic()
                query = self.kb_query(understanding)
                summary_task = asyncio.create_task(self.summarize(llm, model, ticket, understanding, request,
                                                                  chain_task, full))
                evidence = await self.kb.draft_evidence(query, instance_id, request.get("linked_source_ids") or [],
                                                        ticket.get("id"), request.get("own_source_ids") or []) \
                    if query else {g: {"context": "", "entries": [], "candidates": 0, "ranked": []}
                                   for g in KB_DRAFT_GROUPS} | {"linked_not_sent": []}
                t2 = time.monotonic()
                chain = await chain_task
                solution, draft_prompt = await self.suggest(llm, model, ticket, understanding, evidence, request,
                                                            comments, chain)
                summary, summary_debug = await summary_task
                summary = highlights.readable_refs(summary, all_comments)  # [c123] -> [#3, customer, 4 Dec]
                # Added in code: the destination-address warning on top, the Tech Notes in full below.
                destination = highlights.destination_address(understanding, all_comments)
                if spam:  # flagged as spam: the banner and a one-line description, nothing else
                    destination["warning"] = None
                    summary = highlights.one_line(summary)
                open_issue = understanding["current_issue"].get("has_open_issue") and not spam
                tech_notes = highlights.pick_tech_notes(solution, evidence["knowledge"]["entries"]) \
                    if open_issue else []
                # SecondFi incident: its Tech Note first, and the destination address only as an option.
                secondfi = highlights.secondfi_note(evidence["knowledge"]["entries"]) \
                    if open_issue and highlights.mentions_secondfi(all_comments) else None
                if secondfi:
                    tech_notes = [secondfi] + [n for n in tech_notes if n["source_id"] != secondfi["source_id"]]
                    if destination["warning"]:
                        destination["warning"] = highlights.SECONDFI_ADDRESS_NOTE
                    solution["draft"] = (highlights.SECONDFI_DRAFT_LEAD.format(title=secondfi["title"]) + "\n\n"
                                         + (solution.get("draft") or "").lstrip())
                try:
                    note_texts = await self.kb.source_texts(instance_id, [n["source_id"] for n in tech_notes])
                except Exception as e:
                    logger.error(f"Tech Note text lookup failed: {e}")
                    note_texts = {}
                # The written summary and Tech Notes are capped (the notes trimmed first); the banner (first),
                # the address warning and GridScan's checks (last) are added in full.
                lead = tech_notes[:1] if secondfi else []
                summary = highlights.cap_summary(
                    summary, highlights.tech_note_section(tech_notes[len(lead):], note_texts),
                    top=(highlights.spam_banner(spam), highlights.tech_note_section(lead, note_texts),
                         destination["warning"]),
                    bottom=(onchain.summary_section(chain),) if chain else ())
                if chain:  # the same fixed line(s), added in code, in the draft too
                    solution["draft"] = f"{solution['draft'].rstrip()}\n\n{onchain.section(chain)}"
            finally:
                if not chain_task.done():
                    chain_task.cancel()
                    await asyncio.gather(chain_task, return_exceptions=True)
                if summary_task is not None and not summary_task.done():  # draft step failed: stop the summary
                    summary_task.cancel()
                    await asyncio.gather(summary_task, return_exceptions=True)
                await llm.close()
            dry_run = bool(request.get("dry_run"))
            usage = [p["usage"] for p in passes] + [summary_debug["usage"]] + \
                    ([draft_prompt["usage"]] if draft_prompt.get("usage") else [])
            result = {
                "run_id": run_id, "model": model, "instance_id": instance_id,
                "ticket_id": ticket.get("id"),
                "understanding": understanding,
                "summary": summary,
                "tech_notes": tech_notes,
                "destination_address": destination,
                "secondfi_incident": bool(secondfi),
                "spam": spam,
                "solution": solution,
                "onchain": [{**{k: r.get(k) for k in ("address", "ok", "checked_at", "error", "night",
                                                            "thaw_schedule", "receipt_source")},
                             "line": onchain.night_line(r), "redemption_schedule": onchain.thaw_lines(r),
                             "receipt_source_line": onchain.source_lines(r)} for r in chain],
                "sources": {**{g: evidence[g]["entries"] for g in KB_DRAFT_GROUPS},
                            "linked_not_sent": evidence["linked_not_sent"],
                            # this ticket's own saved solutions, never used as evidence for itself
                            "own_ticket_left_out": evidence.get("own_ticket_left_out", [])},
                "source_groups": [{"key": g, "label": GROUP_LABELS[g], "priority": i}
                                  for i, g in enumerate(KB_DRAFT_GROUPS, 1)],
                "warnings": await self.warnings(instance_id) + ([{"code": "knowledge_unavailable", "message":
                            f"Knowledge retrieval failed for this run: {evidence['retrieval']['error']}"}]
                            if (evidence.get("retrieval") or {}).get("error") else []),
                "dry_run": dry_run, "saved": not dry_run,
                "provenance": {
                    "llm": {"provider": "anthropic", "stand_in": False,
                            "key_source": "request" if request.get("api_key") else "environment",
                            "calls": llm.calls},
                    "database": self.database_info(),
                },
                "debug": {
                    "comments": comments,
                    "thread_text": full,
                    "onchain_lookups": chain,
                    "address_checks": [{"ref": c["ref"], **check} for c in comments for check in c["address_checks"]],
                    "chunked": len(passes) > 1, "chunk_chars": chunk_chars,
                    "understanding_passes": passes,
                    "summary_input": summary_debug["input"],
                    "summary_prompt": {"system": summary_debug["system"], "user": summary_debug["user"]},
                    "kb_query": query,
                    "kb_search": {"bm25_mode": self.kb.bm25_mode, "vector": self.kb.vector_status["ok"],
                                  "groups": {g: {"candidates": evidence[g]["candidates"],
                                                 "ranked": evidence[g]["ranked"]} for g in KB_DRAFT_GROUPS}},
                    "draft_prompt": draft_prompt,
                    "usage": {"input_tokens": sum(u["input_tokens"] for u in usage),
                              "output_tokens": sum(u["output_tokens"] for u in usage), "calls": len(usage)},
                    "timings_ms": {"understanding": int((t1 - t0) * 1000), "kb_search": int((t2 - t1) * 1000),
                                   "total": int((time.monotonic() - t0) * 1000)},
                },
            }
        except Exception as e:  # every failed run is logged (unless dry run), then re-raised
            if not request.get("dry_run"):
                await self._log(run_id, {**request, "model": request.get("model") or self.config.default_model},
                                None, f"{type(e).__name__}: {e}" if not isinstance(e, (ValueError, LLMError)) else str(e))
            raise
        if not dry_run:
            await self._log(run_id, request, result, None)
        return result

    async def _log(self, run_id, request, result, error) -> None:
        if self.runs:
            try:
                await self.runs.save(run_id, request, result, error)
            except Exception as e:
                logger.warning(f"Couldn't save run {run_id}: {e}")

    async def search(self, query: str, instance_id: str, linked: list[str]) -> dict:
        evidence = await self.kb.draft_evidence(" ".join(query.split()[:80]), instance_id, linked)
        return {"query": query, "bm25_mode": self.kb.bm25_mode, "vector": self.kb.vector_status["ok"],
                "warnings": await self.warnings(instance_id), "database": self.database_info(),
                "groups": {g: {"label": GROUP_LABELS[g], "entries": evidence[g]["entries"],
                               "candidates": evidence[g]["candidates"], "ranked": evidence[g]["ranked"],
                               "context": evidence[g]["context"]} for g in KB_DRAFT_GROUPS},
                "linked_not_sent": evidence["linked_not_sent"]}
