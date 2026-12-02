"""
FixMyCampus - Local Rule-Based Complaint Category Classifier (Version 1)
-----------------------------------------------------------------------
Provides offline, API-free complaint text categorization using keyword/phrase
weighting, common campus expression matching, and spelling/variation handling.

IMPORTANT:
This is Version 1 — a local rule-based text classifier (NOT a trained ML model
or large language model). It is intentionally decoupled from Flask routes with a
clean, sklearn-compatible interface so a trained ML pipeline can be swapped in
later without changing route logic.
"""

import difflib
import math
import re
from typing import Dict, Any, List, Tuple


OFFICIAL_CATEGORIES: List[str] = [
    "Electrical and Electronics",
    "Plumbing and Water",
    "Infrastructure and Civil Maintenance",
    "IT and Networking",
    "Cleanliness and Sanitation",
    "Teaching and Academic Issues",
    "Library and Laboratory",
    "Safety and Security",
]

CATEGORY_TO_DEPARTMENT: Dict[str, str] = {
    "Electrical and Electronics": "Electrical Maintenance",
    "Plumbing and Water": "Plumbing & Water Supply",
    "Infrastructure and Civil Maintenance": "Civil & Estate Works",
    "IT and Networking": "IT Services & Network Admin",
    "Cleanliness and Sanitation": "Housekeeping & Sanitation",
    "Teaching and Academic Issues": "Academic Affairs",
    "Library and Laboratory": "Library & Lab Management",
    "Safety and Security": "Campus Security & Safety",
}

# Common spelling mistakes / informal campus terms normalized before matching
SPELLING_NORMALIZATIONS: Dict[str, str] = {
    "electricty": "electricity",
    "eletricity": "electricity",
    "electricial": "electrical",
    "eletric": "electric",
    "electirc": "electric",
    "tubelight": "tube light",
    "tubelights": "tube light",
    "switchbord": "switchboard",
    "switchboard": "switch board",
    "wireing": "wiring",
    "wirng": "wiring",
    "spaking": "sparking",
    "shrot": "short",
    "circut": "circuit",
    "aircon": "air conditioner",
    "airconditioner": "air conditioner",
    "plumbng": "plumbing",
    "pluming": "plumbing",
    "leek": "leak",
    "leeking": "leaking",
    "leakege": "leakage",
    "tiolet": "toilet",
    "tolet": "toilet",
    "washrom": "washroom",
    "bathrom": "bathroom",
    "restrom": "restroom",
    "fauset": "faucet",
    "drinage": "drainage",
    "clogg": "clogged",
    "cloged": "clogged",
    "sewerage": "sewage",
    "purifer": "purifier",
    "wifii": "wifi",
    "wi-fi": "wifi",
    "wi fi": "wifi",
    "netwrok": "network",
    "netwrk": "network",
    "intenet": "internet",
    "internt": "internet",
    "projecor": "projector",
    "projecter": "projector",
    "computr": "computer",
    "computor": "computer",
    "routr": "router",
    "printr": "printer",
    "cleanlines": "cleanliness",
    "cleaniness": "cleanliness",
    "unhygenic": "unhygienic",
    "hygine": "hygiene",
    "garbge": "garbage",
    "garabage": "garbage",
    "rubish": "rubbish",
    "dustbn": "dustbin",
    "diry": "dirty",
    "sanitaion": "sanitation",
    "cockroch": "cockroach",
    "profesor": "professor",
    "proffesor": "professor",
    "techer": "teacher",
    "teachng": "teaching",
    "lectur": "lecture",
    "lectrer": "lecturer",
    "timetabel": "timetable",
    "syllbus": "syllabus",
    "sylabus": "syllabus",
    "attendence": "attendance",
    "examinaton": "examination",
    "libray": "library",
    "libary": "library",
    "librry": "library",
    "labortary": "laboratory",
    "laboratary": "laboratory",
    "labratory": "laboratory",
    "microscop": "microscope",
    "experiemnt": "experiment",
    "chemcal": "chemical",
    "apparatas": "apparatus",
    "securty": "security",
    "secuity": "security",
    "harrasment": "harassment",
    "harasment": "harassment",
    "thief": "theft",
    "stollen": "stolen",
    "extinguishr": "extinguisher",
    "trespas": "trespassing",
    "furnture": "furniture",
    "ceilling": "ceiling",
    "celling": "ceiling",
    "windw": "window",
    "bnech": "bench",
    "staircas": "staircase",
    "crak": "crack",
    "pothol": "pothole",
}

# Stop words and generic complaint terms that carry no category signal
GENERIC_STOP_WORDS = {
    "the", "a", "an", "and", "or", "is", "are", "was", "were", "be", "been",
    "in", "on", "at", "to", "for", "of", "with", "from", "by", "near", "this",
    "that", "it", "there", "here", "please", "kindly", "help", "fix", "repair",
    "issue", "problem", "complaint", "broken", "not", "working", "very", "much",
    "bad", "something", "wrong", "check", "needed", "needs", "urgent", "room",
    "block", "floor", "building", "campus", "students", "student", "area",
}

# Weighted keywords and multi-word campus phrases per category
CATEGORY_RULES: Dict[str, Dict[str, float]] = {
    "Electrical and Electronics": {
        "short circuit": 3.4, "electric shock": 3.5, "live wire": 3.4, "live wires": 3.4,
        "power cut": 3.0, "power outage": 3.0, "no power": 3.0, "no electricity": 3.2,
        "air conditioner": 3.0, "ceiling fan": 2.8, "tube light": 2.8, "switch board": 2.8,
        "power socket": 2.8, "plug point": 2.6, "voltage fluctuation": 3.0,
        "electricity": 2.6, "electrical": 2.6, "electric": 2.5, "wiring": 2.5, "wire": 2.2,
        "wires": 2.2, "spark": 2.8, "sparking": 3.0, "sparks": 2.8, "fuse": 2.6,
        "breaker": 2.6, "mcb": 2.8, "inverter": 2.6, "generator": 2.6, "voltage": 2.6,
        "blackout": 2.8, "bulb": 2.2, "light": 1.6, "lights": 1.7, "lighting": 1.8,
        "flicker": 2.2, "flickering": 2.4, "blinking": 2.0, "fan": 2.2, "fans": 2.2,
        "ac": 2.4, "socket": 2.4, "plug": 2.0, "switch": 2.0, "ups": 2.4,
    },
    "Plumbing and Water": {
        "drinking water": 3.2, "water purifier": 3.2, "ro plant": 3.2, "water dispenser": 3.0,
        "water cooler": 3.0, "pipe burst": 3.2, "burst pipe": 3.2, "water leakage": 3.0,
        "water leaking": 3.0, "no water": 3.0, "water supply": 2.8, "flush not working": 3.0,
        "blocked drain": 3.0, "clogged drain": 3.0, "overflowing sink": 3.0,
        "plumbing": 2.8, "plumber": 2.8, "water": 1.9, "pipe": 2.4, "pipes": 2.4,
        "tap": 2.5, "taps": 2.5, "faucet": 2.6, "sink": 2.3, "basin": 2.3,
        "leak": 2.3, "leaking": 2.4, "leakage": 2.6, "drip": 2.0, "dripping": 2.2,
        "drain": 2.5, "drainage": 2.7, "clogged": 2.5, "blockage": 2.2, "toilet": 2.6,
        "flush": 2.6, "washroom": 1.9, "restroom": 1.9, "bathroom": 1.9,
        "overflow": 2.6, "overflowing": 2.6, "sewage": 2.8, "purifier": 2.7,
        "geyser": 2.6, "overhead tank": 2.8, "tank": 1.7,
    },
    "Infrastructure and Civil Maintenance": {
        "ceiling collapse": 3.4, "broken bench": 3.0, "broken chair": 3.0, "broken desk": 3.0,
        "broken window": 3.0, "broken door": 3.0, "door lock": 2.4, "window glass": 2.8,
        "wall crack": 3.0, "cracked wall": 3.0, "peeling paint": 2.8, "broken tile": 3.0,
        "roof leak": 2.8, "waterproofing": 2.8, "civil maintenance": 3.2,
        "furniture": 2.6, "carpenter": 2.8, "carpentry": 2.8, "masonry": 2.8, "civil": 2.6,
        "wall": 2.0, "walls": 2.0, "ceiling": 2.2, "roof": 2.2, "crack": 2.4, "cracks": 2.4,
        "plaster": 2.4, "paint": 2.0, "floor": 1.9, "tile": 2.3, "tiles": 2.3,
        "door": 2.2, "doors": 2.2, "window": 2.3, "windows": 2.3, "glass": 2.0,
        "hinge": 2.4, "handle": 2.0, "railing": 2.5, "stairs": 2.0, "staircase": 2.1,
        "bench": 2.5, "benches": 2.5, "desk": 2.4, "desks": 2.4, "chair": 2.3, "chairs": 2.3,
        "table": 1.9, "podium": 2.2, "pothole": 2.8, "pathway": 2.0, "road": 1.8, "ramp": 2.2,
    },
    "IT and Networking": {
        "wifi not working": 3.4, "no wifi": 3.4, "no internet": 3.4, "internet down": 3.4,
        "smart board": 3.0, "smartboard": 3.0, "student portal": 2.8, "login error": 2.8,
        "audio system": 2.8, "lan cable": 3.0, "ethernet port": 3.0, "projector not working": 3.2,
        "wifi": 2.9, "internet": 2.8, "network": 2.7, "networking": 2.8, "router": 3.0,
        "lan": 2.8, "ethernet": 2.9, "bandwidth": 2.8, "hotspot": 2.6, "ssid": 2.8,
        "computer": 2.6, "computers": 2.6, "pc": 2.4, "desktop": 2.4, "laptop": 2.2,
        "monitor": 2.4, "keyboard": 2.5, "mouse": 2.3, "cpu": 2.5, "projector": 2.9,
        "hdmi": 2.7, "vga": 2.7, "speaker": 2.2, "speakers": 2.2, "microphone": 2.4, "mic": 2.2,
        "printer": 2.7, "scanner": 2.6, "software": 2.5, "server": 2.8, "website": 2.3,
        "portal": 2.3, "erp": 2.6, "biometric": 2.3,
    },
    "Cleanliness and Sanitation": {
        "foul smell": 3.2, "bad smell": 3.0, "overflowing dustbin": 3.2, "overflowing bin": 3.2,
        "dirty washroom": 3.2, "dirty toilet": 3.2, "pest control": 3.2, "slippery floor": 2.8,
        "not cleaned": 3.0, "sweep and mop": 3.0, "garbage pile": 3.2,
        "cleanliness": 2.8, "sanitation": 2.9, "sanitary": 2.7, "hygiene": 2.7,
        "unhygienic": 2.9, "dirty": 2.5, "unclean": 2.7, "filthy": 2.8, "mess": 2.1,
        "garbage": 2.9, "trash": 2.9, "litter": 2.8, "rubbish": 2.8, "waste": 2.5,
        "dustbin": 2.8, "dustbins": 2.8, "smell": 2.3, "stink": 2.6, "stinking": 2.7,
        "odor": 2.6, "spilled": 2.3, "spill": 2.3, "stain": 2.1, "stains": 2.1,
        "dust": 2.0, "dusty": 2.1, "sweep": 2.4, "sweeping": 2.4, "mop": 2.4, "mopping": 2.4,
        "cleaning": 2.4, "clean": 1.8, "pest": 2.7, "cockroach": 3.0, "cockroaches": 3.0,
        "mosquito": 2.6, "mosquitoes": 2.6, "rat": 2.8, "rats": 2.8, "rodent": 3.0, "housekeeping": 2.8,
    },
    "Teaching and Academic Issues": {
        "class cancelled": 3.2, "lecture cancelled": 3.2, "timetable clash": 3.4,
        "exam schedule": 3.2, "syllabus incomplete": 3.2, "internal marks": 3.2,
        "attendance discrepancy": 3.2, "teaching quality": 3.2, "faculty absent": 3.2,
        "lecture": 2.7, "lectures": 2.7, "lecturer": 2.7, "professor": 2.8, "teacher": 2.8,
        "faculty": 2.7, "instructor": 2.7, "teaching": 2.8, "academic": 2.8, "academics": 2.8,
        "timetable": 2.9, "schedule": 2.3, "syllabus": 2.9, "curriculum": 2.9,
        "exam": 2.9, "exams": 2.9, "examination": 3.0, "grades": 2.6, "grade": 2.5,
        "marks": 2.6, "attendance": 2.8, "assignment": 2.5, "course": 2.2, "classes": 2.1,
        "class": 1.8, "classroom": 0.9, "whiteboard": 2.1, "blackboard": 2.1,
        "chalk": 2.0, "duster": 2.0, "notes": 2.0, "semester": 2.4,
    },
    "Library and Laboratory": {
        "reading room": 3.2, "reference book": 3.2, "textbook": 2.8, "textbooks": 2.8,
        "lab equipment": 3.2, "physics lab": 3.2, "chemistry lab": 3.2, "biology lab": 3.2,
        "computer lab": 2.2, "fume hood": 3.4, "safety goggles": 3.0, "book issue": 3.0,
        "return book": 3.0, "library hours": 3.0, "study hall": 2.8,
        "library": 3.0, "librarian": 3.0, "book": 2.6, "books": 2.6, "journal": 2.7,
        "journals": 2.7, "catalog": 2.6, "borrow": 2.3, "magazine": 2.3,
        "laboratory": 3.0, "lab": 2.6, "labs": 2.6, "apparatus": 2.9, "microscope": 3.0,
        "chemical": 2.9, "chemicals": 2.9, "beaker": 2.8, "reagent": 2.9, "specimen": 2.9,
        "experiment": 2.7, "experiments": 2.7, "burner": 2.5, "oscilloscope": 2.9,
    },
    "Safety and Security": {
        "fire hazard": 3.5, "fire extinguisher": 3.4, "fire alarm": 3.4, "cctv camera": 3.2,
        "security guard": 3.2, "dark pathway": 3.0, "street light": 2.5, "unauthorized entry": 3.4,
        "id card": 2.4, "emergency exit": 3.4, "gas leak": 3.5, "unsafe area": 3.2,
        "security": 2.9, "safety": 2.9, "guard": 2.7, "guards": 2.7, "cctv": 3.0,
        "camera": 2.5, "cameras": 2.5, "theft": 3.2, "stolen": 3.2, "stealing": 3.2,
        "robbery": 3.4, "fire": 3.2, "smoke": 2.8, "extinguisher": 3.1, "alarm": 2.8,
        "hazard": 3.0, "hazardous": 3.0, "unsafe": 3.0, "threat": 3.2, "harassment": 3.4,
        "bullying": 3.3, "intimidation": 3.3, "trespass": 3.1, "trespassing": 3.1,
        "stranger": 2.8, "intruder": 3.2, "fight": 3.1, "violence": 3.5, "emergency": 3.0,
        "gate": 2.2, "patrol": 2.8, "first aid": 2.8,
    },
}


class RuleBasedComplaintClassifier:
    """
    Local Version-1 rule-based complaint category classifier.

    Features:
    - Weighted keyword and multi-word expression matching
    - Common typo normalization + conservative fuzzy token matching
    - Explicit ambiguity / insufficient-data detection returning "Needs Admin Review"
    - Sklearn-ready `.predict(title, description)` interface for future ML upgrade
    """

    def __init__(self, confidence_threshold: float = 0.60):
        self.confidence_threshold = confidence_threshold
        self.categories = OFFICIAL_CATEGORIES
        self.category_rules = CATEGORY_RULES
        self.single_token_vocab: Dict[str, List[Tuple[str, float]]] = {}
        for cat, kw_map in self.category_rules.items():
            for term, weight in kw_map.items():
                if " " not in term and len(term) >= 5:
                    self.single_token_vocab.setdefault(term, []).append((cat, weight))
        self.all_fuzzy_words = list(self.single_token_vocab.keys())

    def normalize_text(self, text: str) -> str:
        """Lowercases, strips punctuation, and normalizes common misspellings."""
        if not text:
            return ""
        clean = text.lower()
        clean = re.sub(r"[^a-z0-9\s-]", " ", clean)
        clean = clean.replace("-", " ")
        tokens = clean.split()

        normalized_tokens: List[str] = []
        for tok in tokens:
            if tok in SPELLING_NORMALIZATIONS:
                normalized_tokens.extend(SPELLING_NORMALIZATIONS[tok].split())
            else:
                normalized_tokens.append(tok)

        joined = " ".join(normalized_tokens)
        # Check multi-word expression keys in SPELLING_NORMALIZATIONS too
        for phrase, repl in SPELLING_NORMALIZATIONS.items():
            if " " in phrase and phrase in joined:
                joined = joined.replace(phrase, repl)
        return " ".join(joined.split())

    def _fuzzy_expand_matches(self, tokens: List[str], already_matched: set) -> Dict[str, List[Tuple[str, float, str]]]:
        """Handles spelling typos on >=5 char tokens via conservative fuzzy matching."""
        fuzzy_hits: Dict[str, List[Tuple[str, float, str]]] = {}
        for tok in tokens:
            if len(tok) < 5 or tok in GENERIC_STOP_WORDS or tok in already_matched:
                continue
            matches = difflib.get_close_matches(tok, self.all_fuzzy_words, n=1, cutoff=0.84)
            if matches:
                canon = matches[0]
                if canon == tok:
                    continue
                for cat, weight in self.single_token_vocab.get(canon, []):
                    # Slightly discount fuzzy match vs exact match
                    fuzzy_hits.setdefault(cat, []).append((f"{tok}~{canon}", round(weight * 0.85, 2), canon))
        return fuzzy_hits

    def score_complaint(self, title: str, description: str) -> Tuple[Dict[str, float], Dict[str, List[str]]]:
        """Scores each category using 1.8x title weight + description, exact phrases + fuzzy spelling."""
        norm_title = self.normalize_text(title)
        norm_desc = self.normalize_text(description)
        padded_title = f" {norm_title} "
        padded_desc = f" {norm_desc} "

        scores: Dict[str, float] = {cat: 0.0 for cat in self.categories}
        matched_by_cat: Dict[str, List[str]] = {cat: [] for cat in self.categories}
        matched_exact_tokens = set()

        for cat, kw_map in self.category_rules.items():
            for kw, weight in kw_map.items():
                pat = rf"\b{re.escape(kw)}\b"
                t_hits = len(re.findall(pat, padded_title))
                d_hits = len(re.findall(pat, padded_desc))
                total_hits = t_hits + d_hits
                if total_hits > 0:
                    # Title matches carry stronger diagnostic importance
                    weighted_count = (1.6 * t_hits) + d_hits
                    scores[cat] += weight * (1.0 + 0.45 * math.log(max(1.0, weighted_count)))
                    matched_by_cat[cat].append(kw)
                    if " " not in kw:
                        matched_exact_tokens.add(kw)

        # Conservative fuzzy spelling fallback on tokens that did not match exact single tokens
        combined_tokens = (norm_title + " " + norm_desc).split()
        fuzzy_hits = self._fuzzy_expand_matches(combined_tokens, matched_exact_tokens)
        for cat, items in fuzzy_hits.items():
            for label, f_weight, canon in items:
                if canon not in matched_by_cat[cat]:
                    scores[cat] += f_weight
                    matched_by_cat[cat].append(label)

        return scores, matched_by_cat

    def predict(self, title: str, description: str) -> Dict[str, Any]:
        """
        Analyzes complaint title and description and recommends one of the 8 categories
        or returns 'Needs Admin Review' when text is unclear, insufficient, or multi-category ambiguous.
        """
        title_str = (title or "").strip()
        desc_str = (description or "").strip()
        combined_norm = self.normalize_text(f"{title_str} {desc_str}")
        meaningful_tokens = [
            tok for tok in combined_norm.split()
            if len(tok) > 1 and tok not in GENERIC_STOP_WORDS
        ]

        scores, matched_by_cat = self.score_complaint(title_str, desc_str)
        ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
        top_cat, top_score = ranked[0]
        second_cat, second_score = ranked[1]

        # Collect non-trivial matched keywords for reporting
        non_zero = [(c, round(s, 2)) for c, s in ranked if s > 0]

        # 1. Insufficient or unclear text -> Needs Admin Review (never guess randomly)
        if top_score <= 0.0 or (len(meaningful_tokens) < 2 and top_score < 2.2):
            return {
                "recommended_category": "Needs Admin Review",
                "matching_reason": "Description is unclear or contains insufficient category-specific details.",
                "matched_keywords": matched_by_cat.get(top_cat, []) if top_score > 0 else [],
                "confidence_score": 0.20 if top_score > 0 else 0.0,
                "confidence_pct": 20.0 if top_score > 0 else 0.0,
                "admin_review_required": True,
                "review_status": "Needs Admin Review",
                "suggested_department": "",
                "scores": dict(non_zero),
                "classifier_type": "Local Rule-Based Classifier v1 (ML-Ready)",
            }

        # 2. Multi-category ambiguity:
        # Either top two categories are within 25% of each other (second_score >= 2.0),
        # OR a second category also has strong multi-keyword evidence (>= 4.5 score, >= 2 matched terms, >= 45% of top score)
        relative_margin = (top_score - second_score) / top_score if top_score > 0 else 0.0
        second_matches_count = len(matched_by_cat.get(second_cat, []))
        strong_multi_conflict = (
            second_score >= 4.5
            and second_matches_count >= 2
            and (second_score / top_score) >= 0.45
        )
        if (second_score >= 2.0 and relative_margin < 0.25) or strong_multi_conflict:
            contenders = [
                c for c, s in ranked
                if s >= 2.0 and (((top_score - s) / top_score < 0.28) or (s >= 4.5 and len(matched_by_cat.get(c, [])) >= 2 and (s / top_score) >= 0.45))
            ][:3]
            if len(contenders) < 2:
                contenders = [top_cat, second_cat]
            combined_kws = []
            for c in contenders:
                for kw in matched_by_cat[c][:3]:
                    if kw not in combined_kws:
                        combined_kws.append(kw)
            conf = round(max(0.30, min(0.49, 0.35 + 0.30 * relative_margin)), 2)
            return {
                "recommended_category": "Needs Admin Review",
                "matching_reason": (
                    f"Matched multiple categories without a clear winner "
                    f"({', '.join(contenders)}). Keywords: {', '.join(combined_kws)}."
                ),
                "matched_keywords": combined_kws,
                "confidence_score": conf,
                "confidence_pct": round(conf * 100, 1),
                "admin_review_required": True,
                "review_status": "Needs Admin Review",
                "suggested_department": "",
                "scores": dict(non_zero),
                "classifier_type": "Local Rule-Based Classifier v1 (ML-Ready)",
            }

        # 3. Clear single category winner
        evidence_factor = min(1.0, top_score / 5.5)
        margin_factor = (top_score - second_score) / (top_score + 1.0)
        confidence_score = round(min(0.98, max(0.45, 0.48 + 0.34 * margin_factor + 0.18 * evidence_factor)), 2)
        needs_review = confidence_score < self.confidence_threshold
        top_kws = matched_by_cat.get(top_cat, [])[:6]
        reason = (
            f"Matched {len(top_kws)} keyword/phrase signal(s) for {top_cat}: {', '.join(top_kws)}."
        )

        return {
            "recommended_category": top_cat,
            "matching_reason": reason,
            "matched_keywords": top_kws,
            "confidence_score": confidence_score,
            "confidence_pct": round(confidence_score * 100, 1),
            "admin_review_required": needs_review,
            "review_status": "Needs Admin Review" if needs_review else "Auto-Classified",
            "suggested_department": CATEGORY_TO_DEPARTMENT.get(top_cat, ""),
            "scores": dict(non_zero),
            "classifier_type": "Local Rule-Based Classifier v1 (ML-Ready)",
        }


# Singleton classifier instance
complaint_category_classifier = RuleBasedComplaintClassifier()


def classify_complaint_category(title: str, description: str) -> Dict[str, Any]:
    """
    Public helper for categorizing a campus complaint from its title and description.
    Decoupled from Flask so a trained ML model can replace or wrap this later.
    """
    return complaint_category_classifier.predict(title, description)
