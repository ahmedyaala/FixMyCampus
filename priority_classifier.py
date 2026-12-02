"""
FixMyCampus - Local Rule-Based Complaint Priority Detector
---------------------------------------------------------
Provides free, offline, API-free priority classification across 4 severity levels:
  - Critical: Immediate life/safety dangers (exposed live wires, fire, smoke, shock, collapse)
  - High: Major leaks, multi-room outages, unsafe broken equipment, critical facilities down
  - Medium: Single classroom fan/projector failure, minor plumbing, broken furniture
  - Low: Minor cosmetic damage, small paint problems, non-urgent/minor cleanliness issues

Also enforces deterministic safety escalation rules and safe fallback ('Needs Admin Review')
when a complaint description lacks clear priority/category details.
"""

import re
from typing import Any, Callable, Dict, List, Optional, Tuple


PRIORITY_LEVELS: List[str] = ["Critical", "High", "Medium", "Low"]

# Deterministic life-safety escalation phrases (checked independently of rule scoring)
CRITICAL_SAFETY_PHRASES: List[str] = [
    "exposed live electrical wire", "exposed live electrical wires",
    "exposed live wire", "exposed live wires", "exposed electrical wire",
    "exposed electrical wires", "exposed wire", "exposed wires",
    "live wire", "live wires", "electric shock", "electrocution", "shock hazard",
    "fire", "flame", "flames", "smoke", "burning", "burn smell", "on fire",
    "explosion", "spark", "sparking", "sparks", "short circuit", "high voltage",
    "gas leak", "chemical spill", "toxic", "fumes",
    "major structural danger", "structural danger", "structural collapse",
    "ceiling collapse", "roof collapse", "wall collapse", "collapse",
    "structural crack", "serious immediate safety hazard", "immediate danger",
    "unconscious", "severe bleeding", "assault", "violence", "weapon",
]

HIGH_PRIORITY_PHRASES: List[Tuple[str, float]] = [
    ("major water leakage", 4.0), ("major water leak", 4.0), ("major leak", 3.6),
    ("heavy leakage", 3.6), ("severe water", 3.6), ("burst pipe", 4.0),
    ("pipe burst", 4.0), ("flooding", 3.8), ("flood", 3.5), ("water flooding", 4.0),
    ("overflowing", 3.2), ("overflow", 3.0), ("sewage", 3.6),
    ("multiple classroom", 3.8), ("multiple classrooms", 3.8), ("multiple rooms", 3.6),
    ("entire floor", 3.8), ("whole floor", 3.8), ("entire block", 4.0),
    ("all lights", 3.4), ("all fans", 3.4), ("blackout", 3.6),
    ("power outage", 3.6), ("no power", 3.4), ("no electricity", 3.4),
    ("no water", 3.4), ("water supply stopped", 3.6), ("server down", 3.5),
    ("broken equipment", 3.0), ("safety risk", 3.6), ("safety hazard", 3.8),
    ("broken glass", 3.4), ("shattered glass", 3.6), ("slippery", 3.2),
    ("risk of slipping", 3.4), ("hanging fan", 3.6), ("loose ceiling fan", 3.6),
    ("important facilities", 3.2), ("main washroom", 3.0), ("exam hall", 3.2),
    ("theft", 3.6), ("stolen", 3.6), ("stealing", 3.6), ("harassment", 3.8),
    ("threat", 3.6), ("trespassing", 3.5), ("intruder", 3.8), ("cctv down", 3.2),
    ("emergency", 3.6), ("urgent", 2.8), ("urgently", 2.8), ("immediately", 2.8),
]

MEDIUM_PRIORITY_PHRASES: List[Tuple[str, float]] = [
    ("one classroom fan", 3.6), ("single fan", 3.6), ("fan not working", 3.2),
    ("ceiling fan", 2.6), ("fan", 2.2), ("projector not working", 3.2),
    ("projector", 2.6), ("minor plumbing", 3.2), ("dripping tap", 2.8),
    ("tap leaking", 2.8), ("leaking tap", 2.8), ("slow drain", 2.6),
    ("clogged", 2.6), ("sink", 2.0), ("tap", 2.0),
    ("broken classroom furniture", 3.4), ("broken bench", 2.8), ("broken chair", 2.8),
    ("broken desk", 2.8), ("furniture", 2.4), ("bench", 2.2), ("chair", 2.2),
    ("desk", 2.2), ("door lock", 2.5), ("window latch", 2.5),
    ("flickering", 2.4), ("blinking", 2.2), ("bulb", 2.0), ("tube light", 2.2),
    ("wifi", 2.4), ("router", 2.4), ("internet", 2.2), ("printer", 2.2),
    ("water dispenser", 2.4), ("smell", 2.0), ("dirty", 2.0), ("dustbin", 2.2),
]

LOW_PRIORITY_PHRASES: List[Tuple[str, float]] = [
    ("minor cosmetic damage", 4.0), ("cosmetic damage", 3.8), ("cosmetic", 3.4),
    ("small paint problem", 4.0), ("small paint", 3.8), ("minor paint", 3.8),
    ("faded paint", 3.4), ("peeling paint", 3.2), ("paint mark", 3.4),
    ("repainting", 3.2), ("paint", 2.8), ("wall scratch", 3.2), ("scratch", 2.8),
    ("non-urgent", 3.8), ("non urgent", 3.8), ("when convenient", 3.4),
    ("minor cleanliness", 3.6), ("minor issue", 3.2), ("minor", 2.6),
    ("suggestion", 3.2), ("feedback", 3.2), ("bulletin", 2.8), ("poster", 2.8),
    ("decor", 2.8), ("dusty", 2.4), ("small litter", 3.0), ("scuff", 2.8),
]

TYPO_FIXES: Dict[str, str] = {
    "electricty": "electricity",
    "eletricity": "electricity",
    "eletric": "electric",
    "expossed": "exposed",
    "spaking": "sparking",
    "leeking": "leaking",
    "leakege": "leakage",
    "leek": "leak",
    "pait": "paint",
    "cosmatc": "cosmetic",
    "projecor": "projector",
    "furnture": "furniture",
    "ceilling": "ceiling",
    "stuctural": "structural",
    "securty": "security",
    "wifii": "wifi",
}

GENERIC_WORDS = {
    "the", "a", "an", "and", "or", "is", "are", "was", "were", "in", "on", "at",
    "to", "for", "of", "with", "from", "by", "this", "that", "it", "there",
    "here", "please", "kindly", "help", "fix", "check", "issue", "problem",
    "complaint", "room", "block", "floor", "building", "campus", "needed",
    "needs", "something", "wrong", "soon", "looks", "off", "today", "free",
}


class RuleBasedPriorityClassifier:
    """
    Free, local rule-based priority classifier with safety-rule enforcement
    and safe fallback ('Needs Admin Review') for unclear descriptions.
    """

    def normalize(self, text: str) -> str:
        if not text:
            return ""
        clean = re.sub(r"[^a-z0-9\s-]", " ", text.lower()).replace("-", " ")
        tokens = [TYPO_FIXES.get(tok, tok) for tok in clean.split()]
        return " ".join(tokens)

    def evaluate_safety_rules(
        self,
        title: str,
        description: str,
        category: str = "",
        location: str = "",
    ) -> Tuple[str, str, List[str]]:
        """
        Deterministic safety check independent of general priority scoring.
        Critical life-safety hazards escalate immediately.
        """
        norm = f" {self.normalize(f'{title} {description} {location}')} "
        matched_critical: List[str] = []
        for phrase in CRITICAL_SAFETY_PHRASES:
            if re.search(rf"\b{re.escape(phrase)}\b", norm):
                matched_critical.append(phrase)

        if matched_critical:
            return (
                "Critical",
                f"Critical safety hazard rule triggered by: {', '.join(matched_critical[:3])}.",
                matched_critical[:5],
            )

        # High safety risk fallback for Security/Safety hazards
        if category == "Safety and Security":
            return (
                "High",
                "Safety and Security category triggers immediate High priority escalation.",
                ["Safety and Security"],
            )

        return "", "", []

    def predict(
        self,
        title: str,
        description: str,
        category: str = "",
        location: str = "",
    ) -> Dict[str, Any]:
        """Analyzes title, description, category, and safety risks to assign priority."""
        safety_prio, safety_reason, safety_hits = self.evaluate_safety_rules(
            title, description, category, location
        )
        if safety_prio == "Critical":
            return {
                "recommended_priority": "Critical",
                "priority": "Critical",
                "priority_reason": safety_reason,
                "matched_keywords": safety_hits,
                "confidence_score": 0.96,
                "priority_source": "Safety Rule",
                "safety_escalated": True,
                "needs_review": False,
                "review_status": "Auto-Classified",
            }

        combined_raw = f"{title or ''} {description or ''}"
        norm = f" {self.normalize(combined_raw)} "
        meaningful_tokens = [t for t in norm.split() if len(t) > 1 and t not in GENERIC_WORDS]

        scores: Dict[str, float] = {"High": 0.0, "Medium": 0.0, "Low": 0.0}
        hits: Dict[str, List[str]] = {"High": [], "Medium": [], "Low": []}

        for level, phrase_list in [
            ("High", HIGH_PRIORITY_PHRASES),
            ("Medium", MEDIUM_PRIORITY_PHRASES),
            ("Low", LOW_PRIORITY_PHRASES),
        ]:
            for phrase, weight in phrase_list:
                if re.search(rf"\b{re.escape(phrase)}\b", norm):
                    scores[level] += weight
                    hits[level].append(phrase)

        # Explicit guard: a minor/low issue like "Minor leak" or "small paint problem"
        # shouldn't get bumped to High unless a genuine High phrase also matched.
        if hits["Low"] and not hits["High"]:
            if not any(k in hits["Medium"] for k in ("projector", "fan not working", "one classroom fan", "broken classroom furniture")):
                scores["Low"] += 1.0

        # If Safety Rule flagged High (Safety and Security category), ensure at least High
        if safety_prio == "High" and scores["High"] < 3.5:
            scores["High"] = max(scores["High"], 3.6)
            hits["High"].extend(safety_hits)

        max_score = max(scores.values())

        # Safe fallback for unclear / insufficient complaints (never assign unreliable priority silently)
        if max_score <= 0.0 and len(meaningful_tokens) < 3:
            return {
                "recommended_priority": "Medium",
                "priority": "Medium",
                "priority_reason": "Unclear or insufficient complaint details; flagged for Needs Admin Review rather than relying on automatic priority.",
                "matched_keywords": [],
                "confidence_score": 0.25,
                "priority_source": "Needs Admin Review",
                "safety_escalated": False,
                "needs_review": True,
                "review_status": "Needs Admin Review",
            }

        if max_score <= 0.0:
            return {
                "recommended_priority": "Medium",
                "priority": "Medium",
                "priority_reason": "No clear priority indicators detected; flagged for Needs Admin Review (default triage Medium).",
                "matched_keywords": [],
                "confidence_score": 0.35,
                "priority_source": "Needs Admin Review",
                "safety_escalated": False,
                "needs_review": True,
                "review_status": "Needs Admin Review",
            }

        # Pick strongest level (break ties conservatively in favor of higher urgency)
        ordered = [("High", scores["High"]), ("Medium", scores["Medium"]), ("Low", scores["Low"])]
        best_level, best_score = max(ordered, key=lambda kv: kv[1])
        # Single-word overlap guard: if Low explicitly matched strong cosmetic terms AND Medium matched only a weak single word like 'wall'
        if scores["Low"] >= 3.2 and scores["High"] == 0 and scores["Medium"] <= 2.2:
            best_level, best_score = "Low", scores["Low"]

        matched = hits[best_level][:5]
        reason = (
            safety_reason
            if (best_level == "High" and safety_prio == "High" and not any(h != "Safety and Security" for h in matched))
            else f"Assigned {best_level} priority based on: {', '.join(matched)}."
        )
        conf = round(min(0.95, 0.58 + min(0.35, best_score / 10.0)), 2)

        return {
            "recommended_priority": best_level,
            "priority": best_level,
            "priority_reason": reason,
            "matched_keywords": matched,
            "confidence_score": conf,
            "priority_source": "Safety Rule" if (best_level == "High" and safety_prio == "High") else "Priority Classifier",
            "safety_escalated": best_level == "High" and safety_prio == "High",
            "needs_review": False,
            "review_status": "Auto-Classified",
        }


priority_classifier = RuleBasedPriorityClassifier()


def detect_complaint_priority(
    title: str,
    description: str,
    category: str = "",
    location: str = "",
) -> Dict[str, Any]:
    """Local rule-based priority prediction entry point."""
    return priority_classifier.predict(title, description, category, location)


def classify_priority_with_safety_fallback(
    title: str,
    description: str,
    category: str = "",
    location: str = "",
    priority_fn: Optional[Callable[..., Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Runs priority classification alongside independent safety rules.
    If priority scoring fails or errors, marks 'Needs Admin Review' while still
    escalating Critical/High safety emergencies immediately.
    """
    safety_prio, safety_reason, safety_hits = priority_classifier.evaluate_safety_rules(
        title, description, category, location
    )
    fn = priority_fn or detect_complaint_priority
    try:
        res = fn(title, description, category, location)
        if not isinstance(res, dict) or res.get("recommended_priority") not in PRIORITY_LEVELS:
            raise ValueError("Invalid priority result")
    except Exception:
        fallback_prio = safety_prio if safety_prio in PRIORITY_LEVELS else "Medium"
        return {
            "recommended_priority": fallback_prio,
            "priority": fallback_prio,
            "priority_reason": safety_reason or "Priority detection unavailable; marked Needs Admin Review.",
            "matched_keywords": safety_hits,
            "confidence_score": 0.0,
            "priority_source": "Safety Rule" if safety_prio else "Needs Admin Review",
            "safety_escalated": bool(safety_prio),
            "needs_review": True,
            "review_status": "Needs Admin Review",
        }

    if safety_prio == "Critical" and res["recommended_priority"] != "Critical":
        res["recommended_priority"] = "Critical"
        res["priority"] = "Critical"
        res["priority_source"] = "Safety Rule"
        res["safety_escalated"] = True
        res["priority_reason"] = safety_reason
    elif safety_prio == "High" and res["recommended_priority"] in {"Medium", "Low"}:
        res["recommended_priority"] = "High"
        res["priority"] = "High"
        res["priority_source"] = "Safety Rule"
        res["safety_escalated"] = True
        res["priority_reason"] = safety_reason

    return res
