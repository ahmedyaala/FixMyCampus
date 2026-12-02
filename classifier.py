"""
FixMyCampus - AI Smart Campus Issue Classifier
----------------------------------------------
Provides automated text analysis, categorization, department routing,
priority detection, and confidence scoring for campus issues.

Architected to run lightweight rule-based semantic analysis initially,
with an extensible interface ready for scikit-learn ML pipeline drop-in.
"""

import re
import math
from typing import Dict, Any, List, Tuple

# Official 8 Smart Campus Issue Categories
CATEGORIES: List[str] = [
    "Electrical and Electronics",
    "Plumbing and Water",
    "Infrastructure and Civil Maintenance",
    "IT and Networking",
    "Cleanliness and Sanitation",
    "Teaching and Academic Issues",
    "Library and Laboratory",
    "Safety and Security"
]

# Mapping from Category to Primary Handling Department
CATEGORY_DEPARTMENT_MAP: Dict[str, str] = {
    "Electrical and Electronics": "Electrical Maintenance",
    "Plumbing and Water": "Plumbing & Water Supply",
    "Infrastructure and Civil Maintenance": "Civil & Estate Works",
    "IT and Networking": "IT Services & Network Admin",
    "Cleanliness and Sanitation": "Housekeeping & Sanitation",
    "Teaching and Academic Issues": "Academic Affairs",
    "Library and Laboratory": "Library & Lab Management",
    "Safety and Security": "Campus Security & Safety"
}

# Domain vocabulary for rule-based scoring (weights reflect diagnostic specificity)
CATEGORY_KEYWORDS: Dict[str, Dict[str, float]] = {
    "Electrical and Electronics": {
        "light": 1.5, "lights": 1.5, "lighting": 1.5, "bulb": 2.0, "tube": 1.5,
        "flicker": 2.0, "flickering": 2.2, "blinking": 2.0, "dim": 1.5,
        "fan": 2.0, "fans": 2.0, "ac": 2.5, "air conditioner": 2.8, "cooling": 1.5,
        "wire": 2.0, "wiring": 2.2, "cable": 1.2, "switch": 2.0, "socket": 2.2,
        "plug": 2.0, "power": 1.8, "voltage": 2.5, "short circuit": 3.0, "fuse": 2.5,
        "breaker": 2.5, "blackout": 2.5, "generator": 2.5, "electric": 2.0,
        "electricity": 2.0, "shock": 3.0, "spark": 3.0, "sparking": 3.0, "mcb": 2.5
    },
    "Plumbing and Water": {
        "water": 2.0, "leak": 2.2, "leaking": 2.2, "leakage": 2.5, "pipe": 2.2,
        "pipes": 2.2, "tap": 2.5, "taps": 2.5, "faucet": 2.5, "sink": 2.0,
        "drain": 2.2, "drainage": 2.5, "clog": 2.2, "clogged": 2.5, "blockage": 2.2,
        "toilet": 2.5, "washroom": 2.0, "restroom": 2.0, "flush": 2.5, "overflow": 2.8,
        "overflowing": 2.8, "drip": 2.0, "dripping": 2.0, "sewage": 2.8, "smell water": 2.0,
        "dispenser": 2.2, "drinking water": 2.5, "purifier": 2.5, "ro plant": 2.8,
        "geyser": 2.5, "tank": 1.8, "plumbing": 2.5, "basin": 2.2
    },
    "Infrastructure and Civil Maintenance": {
        "wall": 1.8, "walls": 1.8, "ceiling": 2.0, "crack": 2.2, "cracks": 2.2,
        "paint": 1.8, "peeling": 1.8, "plaster": 2.0, "roof": 2.2, "leakage ceiling": 2.2,
        "floor": 1.8, "tile": 2.0, "tiles": 2.0, "broken tile": 2.5, "marble": 1.5,
        "door": 2.0, "doors": 2.0, "window": 2.0, "windows": 2.0, "glass": 2.0,
        "lock": 2.0, "handle": 1.8, "hinge": 2.0, "stairs": 1.8, "staircase": 1.8,
        "railing": 2.0, "bench": 2.2, "desk": 2.2, "chair": 2.0, "table": 1.8,
        "furniture": 2.2, "podium": 1.8, "pothole": 2.5, "road": 1.8, "pathway": 1.8,
        "civil": 2.5, "masonry": 2.5, "carpenter": 2.5, "carpentry": 2.5
    },
    "IT and Networking": {
        "wifi": 2.8, "wi-fi": 2.8, "internet": 2.5, "network": 2.5, "lan": 2.5,
        "router": 2.8, "signal": 1.8, "ethernet": 2.5, "connection": 1.8,
        "computer": 2.5, "pc": 2.2, "laptop": 2.0, "desktop": 2.2, "monitor": 2.2,
        "projector": 2.8, "hdmi": 2.5, "screen": 1.8, "display": 1.8, "audio": 1.8,
        "sound": 1.5, "speaker": 2.0, "mic": 2.0, "microphone": 2.0, "printer": 2.5,
        "printing": 2.2, "scanner": 2.5, "portal": 2.2, "login": 2.0, "website": 2.0,
        "software": 2.2, "server": 2.5, "ip": 2.0, "it": 1.8
    },
    "Cleanliness and Sanitation": {
        "clean": 1.8, "cleanliness": 2.2, "dirty": 2.2, "trash": 2.5, "garbage": 2.5,
        "dustbin": 2.5, "bin": 2.0, "litter": 2.5, "waste": 2.2, "smell": 2.0,
        "stink": 2.2, "odor": 2.2, "foul": 2.2, "spill": 2.2, "spilled": 2.2,
        "stain": 2.0, "stains": 2.0, "dust": 1.8, "dusty": 1.8, "sweep": 2.0,
        "mop": 2.0, "mopping": 2.0, "pest": 2.5, "cockroach": 2.8, "rodent": 2.8,
        "rat": 2.8, "insect": 2.5, "hygiene": 2.2, "sanitation": 2.5, "sanitary": 2.5,
        "washroom dirty": 2.8, "unclean": 2.2
    },
    "Teaching and Academic Issues": {
        "lecture": 2.5, "lectures": 2.5, "class": 2.0, "classes": 2.0, "classroom": 2.0,
        "professor": 2.5, "teacher": 2.5, "faculty": 2.5, "instructor": 2.5,
        "timetable": 2.5, "schedule": 2.2, "exam": 2.8, "examination": 2.8,
        "test": 1.8, "grade": 2.2, "grades": 2.2, "marks": 2.2, "attendance": 2.5,
        "syllabus": 2.5, "curriculum": 2.5, "course": 2.0, "assignment": 2.2,
        "academic": 2.5, "teaching": 2.5, "blackboard": 2.0, "whiteboard": 2.0,
        "marker": 1.8, "chalk": 1.8, "duster": 1.8
    },
    "Library and Laboratory": {
        "library": 2.8, "book": 2.5, "books": 2.5, "journal": 2.5, "catalog": 2.5,
        "reading room": 2.5, "librarian": 2.8, "borrow": 2.0, "return book": 2.5,
        "lab": 2.5, "laboratory": 2.8, "equipment": 2.2, "apparatus": 2.5,
        "microscope": 2.8, "chemical": 2.8, "chemicals": 2.8, "beaker": 2.5,
        "specimen": 2.8, "burner": 2.5, "fume hood": 3.0, "safety goggles": 2.5,
        "reagent": 2.8, "physics lab": 2.8, "chemistry lab": 2.8, "biology lab": 2.8
    },
    "Safety and Security": {
        "security": 2.5, "guard": 2.5, "theft": 3.0, "stolen": 3.0, "stealing": 3.0,
        "lost": 2.0, "found": 1.5, "cctv": 2.8, "camera": 2.5, "fire": 3.5,
        "extinguisher": 3.0, "alarm": 2.8, "smoke": 3.0, "hazard": 2.8,
        "hazardous": 2.8, "threat": 3.0, "harassment": 3.5, "emergency": 3.2,
        "stranger": 2.5, "trespass": 2.8, "trespassing": 2.8, "gate": 2.0,
        "id card": 2.0, "unsafe": 2.8, "dark area": 2.5, "street light": 2.2,
        "broken lock security": 2.8, "fight": 3.0, "violence": 3.5
    }
}

# Priority indicators
PRIORITY_KEYWORDS: Dict[str, List[str]] = {
    "Critical": [
        "fire", "flame", "flames", "smoke", "spark", "sparking", "short circuit",
        "electric shock", "shock", "electrocution", "exposed wire", "exposed wires",
        "exposed live wire", "exposed live wires", "live wire", "live wires",
        "gas leak", "collapse", "ceiling collapse", "hazard", "threat", "harassment",
        "emergency", "explosion", "danger", "dangerous", "unconscious", "injury",
        "high voltage", "chemical spill", "toxic", "burning", "structural crack",
        "severe bleeding", "assault", "violence"
    ],
    "High": [
        "leak", "leaking", "flood", "flooding", "overflow", "theft", "stolen",
        "exam", "slippery", "broken glass", "blackout", "no water", "no power",
        "urgent", "immediately", "urgent repair", "server down", "risk of slipping",
        "stairs", "staircase", "water fan", "sanitation hazard", "infestation", "burst pipe"
    ],
    "Medium": [
        "flicker", "flickering", "dim", "noisy", "dirty", "smell", "slow", "loose", "stain",
        "clogged", "broken desk", "door lock", "projector", "wifi slow", "dustbin",
        "water dispenser", "tap", "dispenser tap", "chair", "blinking"
    ],
    "Low": [
        "minor", "suggestion", "paint", "aesthetic", "feedback", "general", "cosmetic",
        "scratch", "poster", "bulletin", "decor", "marker"
    ]
}

# Deterministic Safety Rule phrases (checked independently of AI scoring)
CRITICAL_SAFETY_RULES: List[str] = [
    "fire", "flame", "flames", "smoke", "burning", "explosion",
    "electric shock", "electrocution", "exposed live wire", "exposed live wires",
    "exposed wire", "exposed wires", "live wire", "live wires",
    "short circuit", "spark", "sparking", "high voltage",
    "gas leak", "chemical spill", "toxic", "collapse", "ceiling collapse",
    "unconscious", "injury", "severe bleeding", "assault", "violence"
]

HIGH_SAFETY_RULES: List[str] = [
    "flood", "flooding", "burst pipe", "broken glass", "slippery",
    "blackout", "no power", "no water", "sewage", "theft", "stolen",
    "harassment", "threat", "emergency"
]

# Backward compatibility map for previous categories
OLD_CATEGORY_MAP: Dict[str, str] = {
    "Electricity": "Electrical and Electronics",
    "Water": "Plumbing and Water",
    "Cleanliness": "Cleanliness and Sanitation",
    "Furniture": "Infrastructure and Civil Maintenance",
    "Infrastructure": "Infrastructure and Civil Maintenance",
    "Other": "Infrastructure and Civil Maintenance"
}


class SmartCampusClassifier:
    """
    Modular classifier for campus complaints.
    Provides prediction, scoring, priority assignment, and confidence estimation.
    Designed with an sklearn-compatible signature for effortless future ML drop-in.
    """

    def __init__(self, confidence_threshold: float = 0.60):
        self.confidence_threshold = confidence_threshold
        self.categories = CATEGORIES
        self.category_keywords = CATEGORY_KEYWORDS

    def clean_text(self, text: str) -> str:
        """Normalize and tokenize text for robust matching."""
        if not text:
            return ""
        text = text.lower()
        # Replace punctuation with spaces
        text = re.sub(r'[^a-z0-9\s-]', ' ', text)
        return " ".join(text.split())

    def score_text(self, text: str) -> Dict[str, float]:
        """Calculates keyword match score for each category."""
        clean = f" {self.clean_text(text)} "
        scores = {cat: 0.0 for cat in self.categories}

        for cat, kw_dict in self.category_keywords.items():
            for kw, weight in kw_dict.items():
                pattern = rf"\b{re.escape(kw)}\b"
                matches = len(re.findall(pattern, clean))
                if matches > 0:
                    # Logarithmic dampening for repeated mentions of the same keyword
                    scores[cat] += weight * (1.0 + 0.5 * math.log(matches))

        return scores

    def detect_priority(self, text: str, category: str = "", location: str = "") -> str:
        """
        Determines complaint urgency level based on text content, category,
        safety risk keywords, and location sensitivity.
        Returns: 'Critical', 'High', 'Medium', or 'Low'.
        """
        clean = f" {self.clean_text(f'{text} {location}')} "

        # Check critical first (immediate safety hazard / danger)
        for kw in PRIORITY_KEYWORDS["Critical"]:
            if re.search(rf"\b{re.escape(kw)}\b", clean):
                return "Critical"

        # Check high urgency & safety risk
        for kw in PRIORITY_KEYWORDS["High"]:
            if re.search(rf"\b{re.escape(kw)}\b", clean):
                return "High"

        # Category-based default for safety issues
        if category == "Safety and Security":
            return "High"

        # Check medium
        for kw in PRIORITY_KEYWORDS["Medium"]:
            if re.search(rf"\b{re.escape(kw)}\b", clean):
                return "Medium"

        # Check low
        for kw in PRIORITY_KEYWORDS["Low"]:
            if re.search(rf"\b{re.escape(kw)}\b", clean):
                return "Low"

        # Default fallback priority
        return "Medium"

    def predict(self, title: str, description: str, declared_category: str = None, location: str = "") -> Dict[str, Any]:
        """
        Analyzes title and description to produce:
        - predicted_category
        - suggested_department
        - priority
        - confidence (0.0 to 1.0)
        - needs_review (bool)
        - explanation / matched terms
        """
        combined = f"{title} {title} {description}"  # Title has 2x weight
        scores = self.score_text(combined)

        sorted_cats = sorted(scores.items(), key=lambda item: item[1], reverse=True)
        top_cat, top_score = sorted_cats[0]
        second_cat, second_score = sorted_cats[1]

        # Calculate confidence
        if top_score <= 0.0:
            # If no keywords matched, fallback to declared category if valid
            if declared_category and declared_category in self.categories:
                chosen_category = declared_category
            elif declared_category and declared_category in OLD_CATEGORY_MAP:
                chosen_category = OLD_CATEGORY_MAP[declared_category]
            else:
                chosen_category = "Infrastructure and Civil Maintenance"
            confidence = 0.35  # Low confidence fallback
        else:
            chosen_category = top_cat
            # Margin of separation between top candidate and runner up
            margin = (top_score - second_score) / (top_score + 1.0)
            # Base confidence scaled by absolute evidence strength
            evidence_factor = min(1.0, top_score / 5.0)
            confidence = min(0.98, max(0.40, 0.50 + 0.35 * margin + 0.15 * evidence_factor))

            # If user explicitly declared a category and it strongly matches top 2
            if declared_category:
                mapped_declared = OLD_CATEGORY_MAP.get(declared_category, declared_category)
                if mapped_declared == top_cat:
                    confidence = min(0.99, confidence + 0.08)

        confidence = round(confidence, 2)
        confidence_pct = round(confidence * 100, 1)
        needs_review = confidence < self.confidence_threshold

        suggested_department = CATEGORY_DEPARTMENT_MAP.get(chosen_category, "Civil & Estate Works")
        priority = self.detect_priority(f"{title} {description}", chosen_category, location)

        # Extract matched terms for explainability
        matched_terms = []
        clean = f" {self.clean_text(combined)} "
        if chosen_category in self.category_keywords:
            for kw in self.category_keywords[chosen_category]:
                if re.search(rf"\b{re.escape(kw)}\b", clean):
                    matched_terms.append(kw)

        return {
            "category": chosen_category,
            "department": suggested_department,
            "priority": priority,
            "confidence": confidence,
            "confidence_pct": confidence_pct,
            "needs_review": needs_review,
            "review_status": "Review Required" if needs_review else "Auto-Classified",
            "matched_keywords": matched_terms[:6],
            "scores": {k: round(v, 2) for k, v in scores.items() if v > 0}
        }


# Singleton classifier instance
classifier = SmartCampusClassifier()


def evaluate_safety_rules(title: str, description: str, category: str = "", location: str = "") -> Tuple[str, str]:
    """
    Deterministic safety rule evaluator independent of AI scoring.
    Immediately escalates life-safety hazards (fire, electric shock, exposed live wires, etc.).
    Returns (escalated_priority_or_empty, safety_reason).
    """
    raw = f"{title or ''} {description or ''} {location or ''}".lower()
    cleaned = re.sub(r'[^a-z0-9\s-]', ' ', raw)
    normalized = f" {' '.join(cleaned.split())} "

    for rule_kw in CRITICAL_SAFETY_RULES:
        if re.search(rf"\b{re.escape(rule_kw)}\b", normalized):
            return "Critical", f"Critical safety rule triggered by '{rule_kw}'"

    for rule_kw in HIGH_SAFETY_RULES:
        if re.search(rf"\b{re.escape(rule_kw)}\b", normalized):
            return "High", f"Urgent safety rule triggered by '{rule_kw}'"

    if category == "Safety and Security":
        return "High", "Safety and Security category safety rule"

    return "", ""


def classify_complaint(title: str, description: str, declared_category: str = None, location: str = "") -> Dict[str, Any]:
    """Helper function to classify any campus complaint with priority and confidence."""
    return classifier.predict(title, description, declared_category, location)


def classify_with_safety_fallback(
    title: str,
    description: str,
    declared_category: str = None,
    location: str = "",
    classifier_fn=None
) -> Dict[str, Any]:
    """
    Evaluates deterministic safety rules alongside AI classification.
    - Critical safety complaints (fire, electric shock, exposed live wires) are always escalated immediately.
    - If AI classification fails or throws an error, marks the complaint as 'Needs Admin Review'
      instead of silently assigning an unreliable priority.
    """
    mapped_declared = OLD_CATEGORY_MAP.get(declared_category, declared_category) if declared_category else None
    safety_priority, safety_reason = evaluate_safety_rules(title, description, mapped_declared or "", location)

    ai_fn = classifier_fn or classify_complaint
    ai_failed = False
    try:
        res = ai_fn(title, description, declared_category, location)
        if not isinstance(res, dict) or res.get("priority") not in {"Critical", "High", "Medium", "Low"}:
            ai_failed = True
            res = {}
    except Exception:
        ai_failed = True
        res = {}

    if ai_failed:
        fallback_cat = mapped_declared if mapped_declared in CATEGORIES else "Infrastructure and Civil Maintenance"
        fallback_dept = CATEGORY_DEPARTMENT_MAP.get(fallback_cat, "Civil & Estate Works")
        assigned_priority = safety_priority if safety_priority else "Medium"
        return {
            "category": fallback_cat,
            "department": fallback_dept,
            "priority": assigned_priority,
            "confidence": 0.0,
            "confidence_pct": 0.0,
            "needs_review": True,
            "review_status": "Needs Admin Review",
            "priority_source": "Safety Rule" if safety_priority else "Needs Admin Review",
            "safety_escalated": bool(safety_priority),
            "safety_reason": safety_reason or "AI classification failed; flagged for admin review",
            "matched_keywords": [],
            "scores": {}
        }

    # Combine AI result with deterministic safety rules (safety rules always take precedence for Critical)
    final_priority = res["priority"]
    priority_source = "AI Classifier"
    safety_escalated = False

    if safety_priority == "Critical":
        final_priority = "Critical"
        priority_source = "Safety Rule"
        safety_escalated = True
    elif safety_priority == "High" and final_priority in {"Medium", "Low"}:
        final_priority = "High"
        priority_source = "Safety Rule"
        safety_escalated = True

    review_status = res.get("review_status", "Auto-Classified")
    needs_review = bool(res.get("needs_review", False))

    # If AI found zero category keywords AND no safety rule applied, mark Needs Admin Review
    if not res.get("scores") and not safety_priority:
        review_status = "Needs Admin Review"
        needs_review = True
        priority_source = "Needs Admin Review"

    res["priority"] = final_priority
    res["priority_source"] = priority_source
    res["safety_escalated"] = safety_escalated
    res["safety_reason"] = safety_reason
    res["review_status"] = review_status
    res["needs_review"] = needs_review
    return res
