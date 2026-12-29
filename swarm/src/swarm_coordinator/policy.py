"""Shared decisions only. The two drivers own processes, deadlines and Git."""
import json
import sys


def reached(count, threshold):
    return int(count or 0) >= max(1, int(threshold))


def reassess(stale, threshold, used, limit):
    return reached(stale, threshold) and used < max(0, int(limit))


def compare(score, best, close=False):
    return (score is not None and best is not None and best >= 0
            and (score < best or (close and score - best <= 0.5)))


def valid_review(info):
    return (not info.get("error") and not info.get("timed_out") and info.get("returncode", 0) == 0
            and str(info.get("raw_winner", "")).upper() in ("A", "B", "TIE")
            and isinstance(info.get("summary"), str) and bool(info["summary"].strip()))


def valid_tie(outcome, info):
    # The adapter also returns "tie" for missing or malformed verdicts.
    return outcome == "tie" and valid_review(info) and info["raw_winner"].upper() == "TIE"


def observed_pair(info):
    return (all(isinstance(info.get(k), str) and info[k].strip() for k in ("inputs", "a", "b"))
            and info["a"].strip() != info["b"].strip())


def confirmed_regression(info):
    """A preference, a tie, or a mixed result cannot discard the whole candidate."""
    winner = info.get("raw_winner")
    loss = info.get("regression")
    if (not valid_review(info) or winner not in ("A", "B") or info.get("split")
            or info.get("confidence") not in ("medium", "high") or not isinstance(loss, dict)
            or (info.get("mapping") or {}).get(winner) != "baseline"
            or loss.get("side") != ("B" if winner == "A" else "A")):
        return False
    return observed_pair(loss)


def decide(d):
    if d.get("v") != 1:
        raise ValueError("unsupported policy version")
    if d.get("stop") or d.get("remaining", 1) <= 0:
        return "stop"
    if d.get("changed"):
        return "reset"
    if "review" in d:
        info = d["review"]
        if not valid_review(info):
            return "incomplete"
        w = info["raw_winner"].upper()
        if w == "TIE":
            return "tie"
        if w == d["candidate"]:
            return "candidate" if observed_pair(info) and info.get("confidence") in ("medium", "high") else "incomplete"
        return "baseline" if confirmed_regression(dict(info, mapping={w: "baseline"})) else "incomplete"
    if compare(d.get("score"), d.get("best"), d.get("blind")):
        return "compare"
    if reassess(d.get("stale"), d.get("reassess", 3), d.get("used", 0), d.get("limit", 1)):
        return "reassess"
    if reached(d.get("failed"), d.get("failAt", 2)):
        return "diagnose"
    if reached(d.get("repeated"), d.get("repeatAt", 2)):
        return "assign"
    return "build"


if __name__ == "__main__":
    print(json.dumps({"v": 1, "action": decide(json.load(sys.stdin))}))
