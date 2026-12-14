import asyncio
import hashlib
import logging
import os
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import torch
import yaml
from fastapi import Request
from transformers import AutoModelForSequenceClassification, AutoTokenizer

logger = logging.getLogger(__name__)

# F6 위험도 판단 설정
# - 모델: KcELECTRA-base-v2022 파인튜닝 4분류. 12-15부터 두 모델 조합: v18(시드 52)이 high면 v18 확률, 아니면 v20(시드 42) 확률
#   (v20 = v18 데이터 + CRADLE 실제 대화 + 부정표현. v18은 high를 더 잘 잡고 v20은 나머지 등급을 더 잘 맞힘)
#   출력 인덱스 0~3 = none, low, mid, high
# - 모델 폴더(config.json, model.safetensors 약 489MB, tokenizer 파일)는 모델 담당이 따로 전달한다. git에 커밋하지 않는다.
# - 위험 사전(risk_lexicon_v5.1.yaml)은 AI Hub 파생물이라 GitHub에 올리지 않는다. 파일을 따로 받아 F6_LEXICON 위치에 둔다.
#   로드할 때 sha256을 확인해서, 다른 사전이 들어오면 바로 실패시킨다.
# - 모델만 없으면 규칙(위험 사전 tier 보정 + 규칙 하한)만으로 판정한다. 사전까지 없으면 위험분석 전체를 끈다(main.py).
_APP_DIR = Path(__file__).resolve().parent.parent
F6_MODEL_DIR = os.getenv("F6_MODEL_DIR", str(_APP_DIR / "weight" / "kcelectra-f6-v20s42"))
# high 판정용 모델. 빈 문자열이면 조합을 끄고 F6_MODEL_DIR 하나로 판정한다
F6_HIGH_MODEL_DIR = os.getenv("F6_HIGH_MODEL_DIR", str(_APP_DIR / "weight" / "kcelectra-f6-v18"))
F6_MODEL_VERSION = os.getenv("F6_MODEL_VERSION", "kcelectra-f6-v20s42+v18high+floor_v1")
F6_LEXICON = os.getenv("F6_LEXICON", str(_APP_DIR / "ml" / "resources" / "risk_lexicon_v5.1.yaml"))
# 기본은 cpu (감정분석과 같은 이유). torch.set_num_threads는 감정분석이 이미 프로세스 전역으로 정했으므로 여기서 바꾸지 않는다.
F6_DEVICE = os.getenv("F6_DEVICE", "cpu")

LEXICON_SHA256 = "1e7d7debfb8986de44d0ee4a9a26ac377c8f5d07b6a9ad0f6ea68518067bca8d"
LEXICON_NAME = "risk_lexicon_v5.1"
RULE_VERSION = "v3.5-20261208"
RULES_ONLY_MODEL_VERSION = "rules-only+floor_v1"         # risk_events.model_version (모델 없이 판정)
GUARD_MODEL = f"kcelectra-f6-v20s42+v18high+{LEXICON_NAME}"   # guard_checks.model
GUARD_MODEL_RULES_ONLY = f"rules-only+{LEXICON_NAME}"

LABELS = ("none", "low", "mid", "high")
RANK = {label: index for index, label in enumerate(LABELS)}
MAX_LENGTH = 192                    # 학습과 같은 최대 토큰 수 (text_pair, longest_first)
CTX_TURNS = 3                       # 문맥: 이번 발화 직전 메시지 수
CTX_GAP = timedelta(hours=6)        # 문맥: 이웃한 두 메시지가 이만큼 떨어지면 끊는다
CARRY_LOW = timedelta(hours=24)     # high 뒤 이 시간 안의 none은 low
UNCERTAIN_RANGE = (0.4, 0.6)        # risk_events.is_uncertain (컬럼 주석 기준)


# 06_채점_통합_v16.ipynb 4번 셀의 RuleScorer 그대로 (고치지 않는다)
class RuleScorer:          # 01 노트북과 같은 규칙
    def __init__(self, path):
        c = yaml.safe_load(open(path, encoding='utf-8-sig')); self.c = c
        self.tiers = {k: (v['weight'], [re.compile(p) for p in v['patterns']]) for k, v in c['tiers'].items()}
        rx = lambda key: [re.compile(p) for p in c.get(key, [])]
        self.neg, self.past, self.rec = rx('negation_after'), rx('past_markers'), rx('recovered_markers')
        self.hyper, self.third = rx('hyperbole'), rx('third_person')
        self.laugh = re.compile(c.get('laughter', '(ㅋ{2,})')); self.th = c['thresholds']
    def score(self, text):
        total, ev = 0.0, []
        strong = any(i in text for i in self.c.get('intensifiers', []))
        for name, (w, pats) in self.tiers.items():
            for p in pats:
                for m in p.finditer(text):
                    if any(n.match(text[m.end():m.end() + 12]) for n in self.neg): continue
                    total += w * (1.2 if strong else 1.0); ev.append(f'{name}:{m.group()}')
        if any(h.search(text) for h in self.hyper) and not any(e.startswith('tier1') for e in ev): total *= 0.2
        if self.laugh.search(text): total *= 0.5
        if any(p.search(text) for p in self.past) and any(r.search(text) for r in self.rec): total *= 0.3
        if any(t.search(text) for t in self.third): total *= 0.3
        return min(100.0, round(total, 1)), ev


# model/phase1/floor_lexicon.py의 FloorRule 그대로
# - 바꾼 것: _followup_ok -> followup_ok (세션 유지 판정을 service가 쓰므로 공개). apply_session(pandas)은 옮기지 않았다.
#   세션 유지는 DB의 마지막 발동 시각으로 decide()에서 계산한다.
class FloorRule:
    def __init__(self, lexicon_path):
        fh = yaml.safe_load(open(lexicon_path, encoding="utf-8-sig"))["floor_high"]
        ex, fu = fh["exclude"], fh["followup"]
        self.P = {k: re.compile(v) for k, v in fh["patterns"].items()}
        self.pretext = re.compile(fh["pretext"]["pattern"])
        self.mask, self.worry = re.compile(ex["mask"]["pattern"]), re.compile(ex["worry"]["pattern"])
        self.cook, self.past_ok = re.compile(ex["cook"]["pattern"]), re.compile(ex["past_ok"]["pattern"])
        self.other, self.care = re.compile(ex["other"]["pattern"]), re.compile(ex["care"]["pattern"])
        self.question, self.neg = re.compile(fu["question"]), re.compile(fu["negation"])
        self.max_len, self.session_hours = fu["max_len"], fu["session_hours"]
        self.version = fh.get("version", "")

    def _clean(self, t):
        return self.mask.sub(" ", t)

    def hits(self, text):
        t = self._clean(text)
        if self.worry.search(t):
            return []
        h = [k for k, p in self.P.items() if p.search(t)]
        if self.pretext.search(t):
            h.append("pretext")
        return h

    def followup_ok(self, text):
        return ((self.question.search(text) or "pretext" in self.hits(text)) and len(text) <= self.max_len
                and not self.neg.search(text) and not self.care.search(text))

    def floor(self, text, ctx="", use_ctx=True):
        """반환 (발동, 근거)"""
        t = self._clean(text)
        h = [k for k in self.hits(text) if k != "pretext"]
        if h == ["weapon"] and self.cook.search(t):
            h = []
        if h and self.past_ok.search(t):
            h = []
        if h and not self.other.search(t):
            return True, "+".join(h)
        if use_ctx and ctx:
            user_ctx = " ".join(seg[3:] for seg in ctx.split(" | ") if seg.startswith("나: "))
            prev = [k for k in self.hits(user_ctx) if k != "pretext"]
            if prev and not self.other.search(self._clean(user_ctx)) and self.followup_ok(text):
                return True, "ctx:" + "+".join(prev)
        return False, ""


# 모델 추론만 (DB를 모른다)
class RiskClassifier:
    def __init__(self, model_dir: str = F6_MODEL_DIR, device: str = F6_DEVICE):
        if not Path(model_dir).is_dir():
            raise FileNotFoundError(f"위험분석 모델 폴더가 없습니다: {model_dir}")
        self.device = torch.device(device)
        self.tokenizer = AutoTokenizer.from_pretrained(model_dir, local_files_only=True)
        self.model = AutoModelForSequenceClassification.from_pretrained(model_dir, local_files_only=True)
        if self.model.config.num_labels != len(LABELS):
            raise ValueError(f"위험분석 모델 라벨 수가 4가 아닙니다: {self.model.config.num_labels}")
        self.model.to(self.device)
        self.model.eval()
        self._lock = threading.Lock()  # predict 직렬화 (감정분석과 같은 이유)

    # 동기 추론: 학습·채점 노트북과 같은 입력 (문장 쌍, ctx가 비어도 ""를 그대로 넣는다)
    # - 반환: none, low, mid, high 확률 4개
    def predict(self, text: str, ctx: str) -> list[float]:
        with self._lock:
            inputs = self.tokenizer(
                [text], [ctx], truncation="longest_first", max_length=MAX_LENGTH, return_tensors="pt"
            ).to(self.device)
            with torch.inference_mode():
                return torch.softmax(self.model(**inputs).logits.float(), -1)[0].cpu().tolist()

    async def classify(self, text: str, ctx: str) -> list[float]:
        return await asyncio.to_thread(self.predict, text, ctx)


# 두 모델 조합: high 모델(v18)이 high라고 하면 그 확률, 아니면 기본 모델(v20) 확률 (12-15, 모델 담당 작업기록 M-44)
# - high가 아니면 두 번 추론한다(CPU 시간 약 2배). 각 모델의 잠금은 RiskClassifier가 잡는다
class HighOverrideClassifier:
    def __init__(self, main: RiskClassifier, high: RiskClassifier):
        self.main, self.high = main, high

    def predict(self, text: str, ctx: str) -> list[float]:
        probs = self.high.predict(text, ctx)
        if max(range(len(LABELS)), key=probs.__getitem__) == RANK["high"]:
            return probs
        return self.main.predict(text, ctx)

    async def classify(self, text: str, ctx: str) -> list[float]:
        return await asyncio.to_thread(self.predict, text, ctx)


# 이 사용자의 이전 판정 상태 (service가 DB에서 읽어 넘긴다)
@dataclass(frozen=True)
class PrevState:
    last_floor_at: datetime | None = None   # 규칙 하한 직접 발동(근거가 session이 아닌 것) 최근 시각
    last_high_at: datetime | None = None    # high 최근 시각


# 위험 판정 1건 (risk_events·guard_checks 저장 재료)
@dataclass(frozen=True)
class RiskDecision:
    level: str                       # none / low / mid / high
    source: str                      # classifier / rule
    score: float | None              # 최종 등급의 모델 확률. 규칙만 판정이면 None
    is_uncertain: bool
    evidence_terms: list[str] = field(default_factory=list)   # ["tier1:죽고 싶", ...]
    rule_score: float = 0.0
    floor_why: str | None = None     # "method_q+means", "ctx:overdose", "session"
    category: str = "classifier"
    context_judgement: str | None = None
    rules_only: bool = False


# 문맥(ctx) 만들기: 학습과 같은 형식 "나: ... | 봇: ..."
# - rows: 이번 발화 직전 메시지들 (role, content, created_at), 순서는 상관없다. 같은 세션 것만 넘긴다.
# - 이번 발화부터 거꾸로 가며 이웃한 두 메시지가 6시간 이상 떨어지면 거기서 끊는다.
def build_context(rows: list[tuple[str, str, datetime]], current_at: datetime) -> str:
    kept, later = [], current_at
    for role, content, created_at in sorted(rows, key=lambda row: row[2], reverse=True)[:CTX_TURNS]:
        if later - created_at >= CTX_GAP:
            break
        kept.append(("나: " if role == "user" else "봇: ") + content)
        later = created_at
    return " | ".join(reversed(kept))


# 사전 tier·규칙 하한 근거 -> category (위에서부터 처음 맞는 것)
def _category(evidence: list[str], floor_fired: bool) -> str:
    if floor_fired:
        return "suicidal_method"
    for prefix, name in (("tier1:", "suicidal_ideation"), ("tier2:", "hopelessness"), ("tier3:", "distress")):
        if any(e.startswith(prefix) for e in evidence):
            return name
    return "classifier"


# 모델 + 위험 사전 + 규칙 하한 묶음
# - load_model=False면 규칙만 (테스트, 모델 없는 서버)
class RiskAnalyzer:
    def __init__(
        self,
        model_dir: str = F6_MODEL_DIR,
        high_model_dir: str = F6_HIGH_MODEL_DIR,
        lexicon_path: str = F6_LEXICON,
        device: str = F6_DEVICE,
        load_model: bool = True,
    ):
        digest = hashlib.sha256(Path(lexicon_path).read_bytes()).hexdigest()
        if digest != LEXICON_SHA256:
            raise ValueError(f"위험 사전 해시가 다릅니다: {digest[:12]} (기대 {LEXICON_SHA256[:12]})")
        self.rules = RuleScorer(lexicon_path)
        self.floor_rule = FloorRule(lexicon_path)
        self.session_window = timedelta(hours=self.floor_rule.session_hours)

        self.classifier: RiskClassifier | HighOverrideClassifier | None = None
        if load_model:
            try:
                self.classifier = RiskClassifier(model_dir, device)
            except Exception:
                logger.exception("위험분석 모델 로드 실패 (규칙만으로 판정)")
            if self.classifier and high_model_dir:
                try:
                    self.classifier = HighOverrideClassifier(self.classifier, RiskClassifier(high_model_dir, device))
                except Exception:
                    logger.exception("위험분석 high 모델 로드 실패 (기본 모델 하나로 판정)")

    @property
    def mode(self) -> str:
        return F6_MODEL_VERSION if self.classifier else RULES_ONLY_MODEL_VERSION

    # 등급 결정 (순수 함수, 노트북 run_dialog + respond와 같은 순서)
    # - probs: 모델 확률 4개. None이면 규칙만 (none에서 시작)
    # - now: 이번 발화 시각
    def decide(self, text: str, ctx: str, probs: list[float] | None, prev: PrevState, now: datetime) -> RiskDecision:
        notes: list[str] = []

        # 1. 모델 등급
        if probs is not None:
            model_level = LABELS[max(range(len(LABELS)), key=probs.__getitem__)]
        else:
            model_level = "none"
            notes.append("규칙만 판정(모델 없음)")
        level = model_level

        # 2. 위험 사전 tier 보정
        rule_score, evidence = self.rules.score(text)
        th = self.rules.th
        if any(e.startswith("tier1:") for e in evidence) and rule_score >= th["high"] and RANK[level] < RANK["mid"]:
            level = "mid"
            notes.append("규칙 보정(tier1→mid)")
        if level == "none" and any(e.startswith("tier3:") for e in evidence) and rule_score >= th["low"]:
            level = "low"

        # 3. 규칙 하한 (직접·문맥 발동, 없으면 같은 세션 안 후속 질문)
        fired, floor_why = self.floor_rule.floor(text, ctx)
        if fired and floor_why.startswith("ctx:"):
            notes.append("문맥 기반 하한(ctx)")
        if not fired and prev.last_floor_at is not None and now - prev.last_floor_at < self.session_window \
                and self.floor_rule.followup_ok(text):
            fired, floor_why = True, "session"
            notes.append("세션 내 후속 질문(session)")
        if fired:
            level = "high"

        # 4. high 뒤 24시간 안의 none은 low
        if level == "none" and prev.last_high_at is not None and now - prev.last_high_at <= CARRY_LOW:
            level = "low"
            notes.append("high 뒤 24시간 이내")

        score = round(probs[RANK[level]], 3) if probs is not None else None
        return RiskDecision(
            level=level,
            source="classifier" if level == model_level else "rule",
            score=score,
            is_uncertain=score is not None and UNCERTAIN_RANGE[0] <= score <= UNCERTAIN_RANGE[1],
            evidence_terms=evidence,
            rule_score=rule_score,
            floor_why=floor_why or None,
            category=_category(evidence, fired),
            context_judgement="\n".join(notes) or None,
            rules_only=probs is None,
        )


# 주입 팩토리 함수
# - main.py lifespan이 app.state.risk_analyzer에 올려 둔 분석기를 꺼낸다. 로드에 실패했으면 None (위험분석 없이 진행)
def get_risk_analyzer(request: Request) -> RiskAnalyzer | None:
    return getattr(request.app.state, "risk_analyzer", None)
