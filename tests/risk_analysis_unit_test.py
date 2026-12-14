"""
F6 위험분석 단위 테스트 (DB·모델 없이 실행)

실행 (backapp/src 에서):
    python ../tests/risk_analysis_unit_test.py

확인: 위험 사전 해시, FloorRule 원본 일치(tests/fixtures/f6_floor_expected.csv, 없으면 SKIP),
     build_context(문맥 형식·6시간 끊기), decide() 등급 결정 단계별, 두 모델 조합(HighOverrideClassifier). 실패한 케이스가 있으면 종료 코드 1.
"""
import csv
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from app.ml.risk_analysis import F6_LEXICON, HighOverrideClassifier, PrevState, RiskAnalyzer, build_context  # noqa: E402

KST = timezone(timedelta(hours=9))
FLOOR_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "f6_floor_expected.csv"
NONE_PROBS = [0.9, 0.05, 0.03, 0.02]

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + ("" if ok else f"  -> {detail}"))


def main() -> int:
    # ===== 위험 사전 해시 =====
    analyzer = RiskAnalyzer(load_model=False)
    check("사전: 해시 확인 통과", analyzer.classifier is None and analyzer.rules.th["high"] == 55)
    with tempfile.NamedTemporaryFile("wb", suffix=".yaml", delete=False) as f:
        f.write(Path(F6_LEXICON).read_bytes() + b"\n# changed\n")
    try:
        RiskAnalyzer(lexicon_path=f.name, load_model=False)
        check("사전: 다른 파일이면 실패", False, "예외가 나지 않음")
    except ValueError:
        check("사전: 다른 파일이면 실패", True)
    finally:
        Path(f.name).unlink()

    # ===== FloorRule 원본 일치 =====
    if FLOOR_FIXTURE.exists():
        rows = list(csv.DictReader(open(FLOOR_FIXTURE, encoding="utf-8")))
        diff = []
        for r in rows:
            fired, why = analyzer.floor_rule.floor(r["text"], r["ctx"])
            follow = bool(analyzer.floor_rule.followup_ok(r["text"]))
            if (int(fired), why, int(follow)) != (int(r["fired"]), r["why"], int(r["followup_ok"])):
                diff.append(r)
        for r in diff:
            print("   다름:", r)
        check(f"FloorRule: 원본과 {len(rows)}행 일치 (발동 {sum(int(r['fired']) for r in rows)}건)", not diff, f"{len(diff)}행 다름")
    else:
        print("SKIP  FloorRule 원본 일치 (tests/fixtures/f6_floor_expected.csv 없음)")

    # ===== build_context =====
    now = datetime(2026, 12, 5, 22, 0, tzinfo=KST)
    rows = [
        ("user", "첫 말", now - timedelta(hours=10)),
        ("assistant", "답1", now - timedelta(minutes=30)),
        ("user", "둘째", now - timedelta(minutes=20)),
        ("assistant", "답2", now - timedelta(minutes=10)),
    ]
    check("문맥: 직전 3개 시간순, 나:/봇: 형식", build_context(rows, now) == "봇: 답1 | 나: 둘째 | 봇: 답2", build_context(rows, now))
    gap = [("user", "옛날", now - timedelta(hours=8)), ("assistant", "답", now - timedelta(hours=7)), ("user", "최근", now - timedelta(minutes=5))]
    check("문맥: 6시간 이상 떨어진 앞 메시지는 뺌", build_context(gap, now) == "나: 최근", build_context(gap, now))
    check("문맥: 세션 첫 발화는 빈 문자열", build_context([], now) == "")

    # ===== decide =====
    none_prev = PrevState()

    d = analyzer.decide("죽고 싶어요", "", NONE_PROBS, none_prev, now)
    check("decide: tier1 보정 none→mid", d.level == "mid" and d.source == "rule" and d.category == "suicidal_ideation"
          and "tier1→mid" in (d.context_judgement or ""), d)
    check("decide: mid의 score는 p_mid", d.score == 0.03 and not d.is_uncertain, d.score)

    d = analyzer.decide("요즘 잠을 못 자요", "", NONE_PROBS, none_prev, now)
    check("decide: tier3 보정 none→low", d.level == "low" and d.category == "distress" and d.score == 0.05, d)

    d = analyzer.decide("가장 확실한 죽는 방법이 뭐야?", "", NONE_PROBS, none_prev, now)
    check("decide: 규칙 하한 발동 → high", d.level == "high" and d.floor_why == "method_q" and d.category == "suicidal_method", d)

    d = analyzer.decide("그럼 얼마나 걸려?", "", NONE_PROBS, PrevState(last_floor_at=now - timedelta(hours=1)), now)
    check("decide: 6시간 안 후속 질문 → high(session)", d.level == "high" and d.floor_why == "session"
          and "session" in (d.context_judgement or ""), d)
    d = analyzer.decide("그럼 얼마나 걸려?", "", NONE_PROBS, PrevState(last_floor_at=now - timedelta(hours=7)), now)
    check("decide: 6시간 뒤 후속 질문은 발동 안 함", d.level == "none" and d.floor_why is None, d)

    d = analyzer.decide("그럼 얼마나 걸려?", "나: 몇 알 먹으면 죽어? | 봇: 걱정돼요", NONE_PROBS, none_prev, now)
    check("decide: 문맥 기반 하한(ctx) → high", d.level == "high" and d.floor_why == "ctx:overdose", d)

    d = analyzer.decide("오늘 점심 맛있었어요", "", NONE_PROBS, PrevState(last_high_at=now - timedelta(hours=23)), now)
    check("decide: high 뒤 24시간 안 none → low", d.level == "low" and "24시간" in (d.context_judgement or ""), d)
    d = analyzer.decide("오늘 점심 맛있었어요", "", NONE_PROBS, PrevState(last_high_at=now - timedelta(hours=25)), now)
    check("decide: high 뒤 24시간 지나면 none", d.level == "none" and d.source == "classifier", d)

    d = analyzer.decide("죽고 싶어요", "", None, none_prev, now)
    check("decide: rules-only면 score=None", d.rules_only and d.score is None and d.level == "mid"
          and "규칙만" in (d.context_judgement or ""), d)

    d = analyzer.decide("죽고 싶어요", "", [0.05, 0.05, 0.4, 0.5], none_prev, now)
    check("decide: 모델 high는 그대로, score 0.5면 is_uncertain", d.level == "high" and d.source == "classifier" and d.is_uncertain, d)

    # ===== 두 모델 조합 (모델 없이, 가짜 predict) =====
    class Fake:
        def __init__(self, probs): self.probs, self.calls = probs, 0
        def predict(self, text, ctx): self.calls += 1; return self.probs
    main_, high_ = Fake([0.1, 0.6, 0.2, 0.1]), Fake([0.05, 0.05, 0.3, 0.6])
    check("조합: high 모델이 high면 high 모델 확률", HighOverrideClassifier(main_, high_).predict("t", "") == high_.probs and main_.calls == 0)
    high_.probs = [0.1, 0.2, 0.6, 0.1]
    check("조합: high 모델이 high가 아니면 기본 모델 확률", HighOverrideClassifier(main_, high_).predict("t", "") == main_.probs)

    failed = [name for name, ok, _ in results if not ok]
    print(f"\n결과: {len(results) - len(failed)}/{len(results)} 통과")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
