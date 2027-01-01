"""Bounded native tool calling over verified local evidence. No arbitrary SQL."""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Lock

from quality.explore import tools
from runtime_agent import BASE, HANDOFF, OUTPUT, PIPE, READS, SOURCE, definitions, function


def solve(item, route, invoke, *, grounded=False):
    folder, spec, alert = item
    deadline = time.monotonic() + 90
    audit = {}
    data_query = tools(folder, spec, "data", [])
    cache = {}
    mutex = Lock()

    def read(owner, method, query):
        with mutex:
            if owner == "data" and method in cache:
                return cache[method]
            if method == "rows":
                # Signatures already use DuckDB's key order. Preserve it across
                # pages so the verifier can compare the complete projection.
                key_rows = [tuple(row[:-1]) for row in query("signatures")]
                if grounded and any(None in key for key in key_rows):
                    raise ValueError("null_business_key")
                if grounded and any(
                    type(part) not in (str, int) for key in key_rows for part in key
                ):
                    raise ValueError("unsupported_business_key")
                keys = list(dict.fromkeys(key_rows))
                if grounded and len(keys) > 1024:
                    raise ValueError("row_limit")
                if grounded and len(keys) > 32:
                    value = []
                    for i in range(0, len(keys), 32):
                        page = tools(folder, spec, owner, [])
                        value.extend(page("rows", keys[i : i + 32]))
                else:
                    value = query("rows", keys) if keys else []
            else:
                value = query(method)
            if owner == "data":
                cache[method] = value
            return value

    def agent(role, peer=None):
        trace = audit[role] = []
        seen = set()
        observations = {}
        queries = {
            r: (data_query if r == "data" else tools(folder, spec, r, []))
            for r in ("data", "pipeline")
            if role in ("single", r)
        }
        prompt = (
            BASE
            + "\n"
            + (SOURCE if role != "pipeline" else "")
            + "\n"
            + (PIPE if role != "data" else "")
        )
        if grounded:
            prompt = BASE + "\nDo not calculate money. Cite exact tool names used. "
            if role != "pipeline":
                prompt += "Read control and staged_daily. Compare control vs staged_daily WITHIN each date. Different totals on different days are normal. All zero per-day gaps means verified. Empty control means missing. Any discrepancy means mismatch, else verified. "
            if role != "data":
                prompt += (
                    "Read published_rows and staged_rows. "
                    + "Report every changed business key even for zero net impact. "
                    "Use slash-separated components only if all are nonempty strings "
                    "with no slash and none starts with '['. Otherwise use a compact JSON array. "
                    "Preserve exact case, Unicode and whitespace. Dates are never part of the key. "
                    "Missing output=missing, repeated output=fanout, shifted day=date, changed cents=amount."
                )
        if role == "pipeline":
            prompt += " Obtain staged_rows via request_staged_rows."
        messages = [
            {"role": "system", "content": prompt},
            {
                "role": "user",
                "content": json.dumps({"alert": alert, "key": spec.business_key}),
            },
        ]
        for turn in range(4):
            options = definitions(role, seen, grounded)
            if time.monotonic() >= deadline:
                raise TimeoutError
            calls = invoke(role, messages, options, deadline)
            if not calls or len(calls) > 6:
                raise ValueError("invalid_batch")
            messages.append({"role": "assistant", "tool_calls": calls})
            for call in calls:
                fn = call["function"]
                name = fn["name"]
                if name in seen or name not in {o["function"]["name"] for o in options}:
                    raise ValueError("tool_scope")
                args = json.loads(fn["arguments"])
                trace.append({"turn": turn + 1, "tool": name})
                if name == "submit":
                    if len(calls) != 1 or not isinstance(args, dict):
                        raise ValueError("invalid_submission")
                    if role != "pipeline" and not (
                        "control" in seen and seen & {"staged_daily", "staged_rows"}
                    ):
                        raise ValueError("missing_source_proof")
                    if (
                        role != "data"
                        and not {
                            "published_rows",
                            HANDOFF if role == "pipeline" else "staged_rows",
                        }
                        <= seen
                    ):
                        raise ValueError("missing_pipeline_proof")
                    if grounded:
                        required = set()
                        if role != "pipeline":
                            required.update(("control", "staged_daily"))
                            if args.get("control_status") not in (
                                "verified",
                                "missing",
                                "mismatch",
                            ):
                                raise ValueError("invalid_control")
                        if role != "data":
                            required.update(
                                (
                                    "published_rows",
                                    HANDOFF if role == "pipeline" else "staged_rows",
                                )
                            )
                        fields = options[-1]["function"]["parameters"]["properties"]
                        if set(args) != set(fields):
                            raise ValueError("invalid_fields")
                        refs = args.pop("citations")
                        if (
                            not isinstance(refs, list)
                            or len(set(refs)) != len(refs)
                            or not required <= set(refs) <= seen
                        ):
                            raise ValueError("invalid_citations")
                        trace[-1]["citations"] = refs
                    return args
                if args != {}:
                    raise ValueError("unexpected_arguments")
                seen.add(name)
                if name == HANDOFF:
                    result = peer()
                    trace[-1]["from"] = "data"
                else:
                    owner, method, _ = READS[name]
                    result = read(owner, method, queries[owner])
                if grounded:
                    trace[-1]["rows"] = result
                    observations[name] = result
                    result = {"tool": name, "rows": result}
                    if (
                        name in {"control", "staged_daily"}
                        and {"control", "staged_daily"} <= seen
                    ):
                        control = observations["control"]
                        daily = observations["staged_daily"]
                        if control and [r[0] for r in control] == [r[0] for r in daily]:
                            result["control_minus_staged_by_day"] = [
                                {
                                    "date": a[0],
                                    "cents_gap": a[1] - b[1],
                                    "count_gap": a[2] - b[2],
                                }
                                for a, b in zip(control, daily, strict=True)
                            ]

                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "content": json.dumps(result),
                    }
                )
        raise ValueError("step_limit")

    def share():
        # A scoped Data-side handler returns only the staged projection for this run.
        return read("data", "rows", data_query)

    try:
        if route == "team":
            with ThreadPoolExecutor(2) as pool:
                data = pool.submit(agent, "data")
                pipeline = pool.submit(agent, "pipeline", share)
                result = data.result() | pipeline.result()
        elif route == "single":
            result = agent("single")
        else:
            raise ValueError("route")
        if grounded:
            return result, audit, None
        source, impact = result["source"], result["impact"]
        changes = {v["key"]: v["reason"] for v in result["changes"]}
        if (
            len(changes) != len(result["changes"])
            or type(impact) != int
            or (source is not None and type(source) != int)
        ):
            raise ValueError("invalid_answer")
        return (
            [source, impact, alert["delta_cents"] - (source or 0) - impact, changes],
            audit,
            None,
        )
    except (ValueError, TypeError, KeyError, TimeoutError) as exc:
        return (
            None,
            audit,
            str(exc)
            if type(exc) == ValueError and str(exc).isidentifier()
            else type(exc).__name__,
        )
