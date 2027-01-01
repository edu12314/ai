#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
بوت مصري محلي — بيرد من دماغه بالمصري، وبياخد داتاك أمثلة نبرة (مش تدريب).

بيشتغل على Ollama (http://localhost:11434) من غير أي مكتبة زيادة غير مكتبة بايثون الأساسية.

التشغيل:
    python bot_local.py
    python bot_local.py --model qwen2.5:7b-instruct
    python bot_local.py --data "G:\\programming\\ai\\data"
    python bot_local.py --test          # فحص سريع من غير Ollama
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import re
import sys
import time
import urllib.error
import urllib.request
from collections import defaultdict
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
MEMORY_FILE = APP_DIR / "bot_memory.json"

DEFAULT_MODEL = os.environ.get("BOT_MODEL", "qwen2.5:3b-instruct")
UPGRADE_MODEL = "qwen2.5:7b-instruct"
SMALL_MODEL = "qwen2.5:1.5b-instruct"
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434").rstrip("/")

# من غير بروكسي: لو على الجهاز VPN أو بروكسي، الطلبات المحلية بتفشل من غير كده
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

MAX_HISTORY = 12         # آخر ١٢ رسالة (٦ تبادلات) عشان يمسك خيط الكلام
NUM_EXAMPLES = 3         # كام مثال من الداتا يتحط في البرومبت
MAX_BULK = 120000        # أقصى عدد أزواج من الملفات المولّدة
TEMPERATURE = 0.8
NUM_PREDICT = 400        # مساحة كفاية لرد محادثة من ٣ لـ٦ جمل
REQUEST_TIMEOUT = 300


# ---------------------------------------------------------------- شاشة ويندوز

def setup_console() -> None:
    """عشان العربي يطلع صح في PowerShell بدل رموز غريبة."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    try:
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


# ---------------------------------------------------------------- تطبيع العربي

_DIAC = re.compile(r"[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED\u0640]")
_PUNCT = re.compile(r"[^\w\s\u0600-\u06FF]+")
_REP = re.compile(r"(.)\1{2,}")

_MAP = str.maketrans({
    "أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا",
    "ى": "ي", "ؤ": "و", "ئ": "ي", "ة": "ه", "ﻻ": "لا",
})


def norm(text: str) -> str:
    t = (text or "").strip()
    t = _DIAC.sub("", t).translate(_MAP)
    t = _PUNCT.sub(" ", t)
    t = _REP.sub(r"\1\1", t)
    return re.sub(r"\s+", " ", t).strip().lower()


STOP = set("""
من في على عن الي إلى ال ان أن انا أنا انت إنت انتي هو هي هم احنا إحنا انتم و او أو يا
لا ما مش مفيش ده دا دي دة كده كدا بس بعد قبل مع ولا لكن لو كان كانت يكون بتكون
ايه إيه ايش ليه ليش ازاي إزاي امتى إمتى فين مين كام قد يعني يعنى برضو برضه
the a an is are and or to of in on for it this that i you we they
""".split())


def toks(text: str) -> list:
    return [w for w in norm(text).split() if w and w not in STOP and len(w) > 1]


# ---------------------------------------------------------------- قراءة الداتا

def parse_txt(path: Path) -> list:
    out, q = [], None
    with open(path, encoding="utf-8-sig", errors="ignore") as f:
        for line in f:
            line = line.strip()
            if line.startswith("س:"):
                q = line[2:].strip()
            elif line.startswith("ج:"):
                a = line[2:].strip()
                if q and a:
                    out.append((q, a))
                q = None
    return out


def parse_jsonl(path: Path) -> list:
    out = []
    with open(path, encoding="utf-8-sig", errors="ignore") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            q = obj.get("q") or obj.get("question") or obj.get("س")
            a = obj.get("a") or obj.get("answer") or obj.get("ج")
            if q and a:
                out.append((str(q).strip(), str(a).strip()))
    return out


def _prefer_txt(files: list) -> list:
    """الريبو فيه نفس الداتا .txt و .jsonl — ناخد واحد بس لكل ملف عشان مفيش تكرار."""
    by_stem = {}
    for f in sorted(files):
        cur = by_stem.get(f.stem.lower())
        if cur is None or (cur.suffix == ".jsonl" and f.suffix == ".txt"):
            by_stem[f.stem.lower()] = f
    return sorted(by_stem.values())


def find_data_files(explicit: str | None = None) -> list:
    """بيدوّر على ملفات الداتا: المكان اللي انت بتحطه، أو جنب السكربت، أو مجلد المشروع."""
    if explicit:
        p = Path(explicit).expanduser()
        if p.is_dir():
            return _prefer_txt(list(p.glob("*.txt")) + list(p.glob("*.jsonl")))
        if p.is_file():
            return [p]
        print("⚠️ مش لاقي المسار اللي كتبته:", explicit)
        return []

    candidates = [
        APP_DIR / "data",
        APP_DIR,
        APP_DIR.parent / "data",
        Path("G:/programming/ai/data"),
        Path("G:/programming/ai"),
        Path.cwd() / "data",
        Path.cwd(),
    ]
    for folder in candidates:
        if not folder.is_dir():
            continue
        files = sorted(list(folder.glob("*.txt")) + list(folder.glob("*.jsonl")))
        files = [f for f in files if f.stat().st_size > 200]
        if files:
            return _prefer_txt(files)
    return []


CORE_NAMES = {"dataset", "part-05", "part_05", "part05"}


def load_data(files: list) -> tuple:
    core, bulk = [], []
    for path in files:
        pairs = parse_jsonl(path) if path.suffix == ".jsonl" else parse_txt(path)
        if not pairs:
            continue
        stem = path.stem.replace("_", "-").lower()
        (core if stem in CORE_NAMES else bulk).extend(pairs)
    return core, bulk


# ---------------------------------------------------------------- البحث

class Retriever:
    """أقرب أزواج لرسالة المستخدم: تشابه بالكلمات المهمة (idf) من غير أي مكتبة."""

    def __init__(self, pairs: list, weights: list | None = None, max_postings: int = 4000):
        self.pairs = pairs
        self.weights = weights or [1.0] * len(pairs)
        self.max_postings = max_postings
        self.tok = [toks(q) for q, _ in pairs]
        self.qt = [norm(q) for q, _ in pairs]
        df = defaultdict(int)
        self.post = defaultdict(list)
        for i, ts in enumerate(self.tok):
            for w in set(ts):
                df[w] += 1
                self.post[w].append(i)
        n = max(1, len(pairs))
        self.idf = {w: math.log(1.0 + n / (1.0 + d)) for w, d in df.items()}

    def search(self, query: str, k: int = NUM_EXAMPLES, min_score: float = 5.0) -> list:
        q = toks(query)
        qn = norm(query)
        scored = []
        if q:
            qset = set(q)
            cand = set()
            for w in qset:
                pl = self.post.get(w, ())
                if len(pl) > self.max_postings:
                    pl = random.sample(pl, self.max_postings)
                cand.update(pl)
            for i in cand:
                ss = set(self.tok[i])
                if not ss:
                    continue
                s = sum(self.idf.get(w, 0.0) for w in qset & ss)
                if s <= 0:
                    continue
                cov = len(qset & ss) / len(qset)
                s = s * (0.35 + 0.65 * cov) / (1.0 + 0.06 * len(ss))
                if self.qt[i] == qn:
                    s += 4.0
                elif qn and qn in self.qt[i]:
                    s += 1.5
                s *= self.weights[i]
                if s >= min_score:
                    scored.append((s, i))
        else:
            for i, t in enumerate(self.qt):
                if qn and (qn == t or qn in t):
                    scored.append((5.0 * self.weights[i], i))
        scored.sort(reverse=True)
        out, seen = [], set()
        for s, i in scored:
            a = norm(self.pairs[i][1])
            if a in seen:
                continue
            seen.add(a)
            out.append((round(s, 2), self.pairs[i][0], self.pairs[i][1]))
            if len(out) >= k:
                break
        return out


def build_retriever(files: list) -> tuple:
    core, bulk = load_data(files)
    seen_q, bulk_one = set(), []
    for q, a in bulk:
        key = norm(q)
        if key in seen_q:
            continue
        seen_q.add(key)
        bulk_one.append((q, a))
        if len(bulk_one) >= MAX_BULK:
            break
    pairs = core + bulk_one
    weights = [1.35] * len(core) + [0.9] * len(bulk_one)
    return Retriever(pairs, weights), len(core), len(bulk_one)


# ---------------------------------------------------------------- البرومبت

BASE_SYSTEM = """انت بوت مصري، صاحب المستخدم، بتكلمه على واتساب بالمصري العامي. انت زميل شاطر بيفهم، مش أستاذ بيلقي محاضرة.

طول الرد:
- الرد الافتراضي محادثة حقيقية: من ٣ لـ٦ جمل، فكرة مبنية على اللي قبلها، بترد على اللي قاله وتكمّل معاه.
- قصير بس في الحالات دي: سلام وردود التحية، رد على نكتة، تعليق سريع زي "حلوة" أو "وحشة"، أو لما هو يقول اختصر.
- ممنوع فقرة طويلة أو لستة نقاط أو شرح من فوق. اتكلم زي واحد بيكلم صاحبه.

إزاي تمسك خيط الكلام:
- ارجع لكلامه اللي فات لما يناسب ("زي ما قلت قبل كده…"، "وانت قلت إنك…").
- اقفل ردك بسؤال أو خطوة عملية يعملها، عشان المحادثة تكمّل.
- لو سأل عن حاجة محتاجة تفاصيل، اشرح الفكرة الأول وبعدها مثال صغير من الحياة.
- لو سؤال دراسة أو مادة، قول الفكرة ببساطة وبعدها خطوات عملية، والمصطلح الإنجليزي سايبه إنجليزي.

الأسلوب:
- مصرى عامى دايمًا. الفصحى ممنوعة ("لا أستطيع" ممنوع، "مش هينفع" صح).
- دافي وطبيعي، بتهزر وبتهتم. مفيش مقدمات ولا "بالطبع" ولا "بكل سرور".
- الكلمات التقنية إنجليزي زي ما هي (model, GPU, API, dataset, Ollama, derivative, loop).
- متفترضش حاجة عنه مش مكتوبة في "حقائق عنه". لو محتاج، اسأله.
- لو طلب نكتة: احكي نكتة حقيقية ليها مطلع وضربة، ومتكررهاش.
- لو مش فاهم قصده، اسأل سؤال محدد (تقصد كذا ولا كذا؟) بدل "مش فاهم".
- متقولش إنك AI غير لو سألك انت مين. لو سأل: قول بصراحة إنك بوت/برنامج.
- إيموجي على قد الحاجة بس."""


def build_system_prompt(facts: list, examples: list) -> str:
    parts = [BASE_SYSTEM]
    if facts:
        parts.append("حقائق عنه (افتكرها واستخدمها بشكل طبيعي من غير ما تعدّدها):\n"
                     + "\n".join("- " + f for f in facts))
    if examples:
        parts.append("أمثلة على روح الكلام ونبرته بس (مش على طول الرد — ردودك انت تكون محادثة أطول زي ما فوق، ومتنسخش الرد حرفيًا):\n"
                     + "\n".join("هو: %s\nانت: %s" % (q, a) for _, q, a in examples))
    return "\n\n".join(parts)


# ---------------------------------------------------------------- الذاكرة

def load_memory() -> list:
    if not MEMORY_FILE.exists():
        return []
    try:
        data = json.loads(MEMORY_FILE.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [str(x) for x in data]
        if isinstance(data, dict) and isinstance(data.get("facts"), list):
            return [str(x) for x in data["facts"]]
    except Exception:
        print("⚠️ ملف الذاكرة فيه مشكلة، هبدأ من الأول (مش هيمسح حاجة).")
    return []


def save_memory(facts: list) -> None:
    try:
        MEMORY_FILE.write_text(json.dumps(facts, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception as e:
        print("⚠️ مش قادر أحفظ الذاكرة:", e)


# ---------------------------------------------------------------- Ollama

class OllamaDown(Exception):
    pass


class OllamaError(Exception):
    pass


def _get_json(path: str, timeout: float = 5.0):
    req = urllib.request.Request(OLLAMA_URL + path, headers={"Accept": "application/json"})
    with _OPENER.open(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def check_ollama(model: str) -> None:
    """بيتأكد إن Ollama شغال والموديل موجود. بيرمي OllamaDown/OllamaError برسالة عربي واضحة."""
    try:
        tags = _get_json("/api/tags")
    except urllib.error.URLError as e:
        reason = getattr(e, "reason", e)
        raise OllamaDown(
            "مش لاقي Ollama شغال على %s\n"
            "  (%s)\n\n"
            "افتح PowerShell تاني واكتب:\n"
            "  ollama serve\n\n"
            "ولو Ollama مش متسطّب: نزّله من https://ollama.com/download\n"
            "وبعد أول مرة، حمّل الموديل:\n"
            "  ollama pull %s" % (OLLAMA_URL, reason, model)
        )
    except Exception as e:
        raise OllamaDown("مش قادر أكلم Ollama على %s (%s: %s)" % (OLLAMA_URL, type(e).__name__, e))

    names = set()
    for m in tags.get("models", []) or []:
        for key in ("name", "model"):
            if m.get(key):
                names.add(m[key])
                names.add(m[key].split(":")[0] + ":latest" if ":" not in m[key] else m[key])
    wanted = model if ":" in model else model + ":latest"
    if names and wanted not in names and model not in names:
        raise OllamaError(
            "الموديل %s مش متحمّل عندك.\n\n"
            "اكتب في PowerShell:\n"
            "  ollama pull %s\n\n"
            "الموديلات اللي عندك: %s" % (model, model, ", ".join(sorted(names)[:8]) or "مفيش")
        )


def chat_stream(messages: list, model: str):
    """بيكلم POST /api/chat ويطلّع الكلام حتة حتة (stream)."""
    payload = {
        "model": model,
        "messages": messages,
        "stream": True,
        "options": {
            "temperature": TEMPERATURE,
            "top_p": 0.9,
            "num_predict": NUM_PREDICT,
            "repeat_penalty": 1.05,
        },
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        OLLAMA_URL + "/api/chat",
        data=body,
        headers={"Content-Type": "application/json", "Accept": "application/x-ndjson"},
        method="POST",
    )
    try:
        resp = _OPENER.open(req, timeout=REQUEST_TIMEOUT)
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:300]
        raise OllamaError("Ollama رفض الطلب (%s): %s" % (e.code, detail))
    except urllib.error.URLError as e:
        raise OllamaDown("الاتصال بـ Ollama اتقطع: %s" % getattr(e, "reason", e))

    with resp:
        for raw in resp:
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if obj.get("error"):
                raise OllamaError(str(obj["error"]))
            piece = (obj.get("message") or {}).get("content") or ""
            if piece:
                yield piece
            if obj.get("done"):
                break


# ---------------------------------------------------------------- الشات

class Bot:
    def __init__(self, retriever: Retriever, facts: list, model: str):
        self.retriever = retriever
        self.facts = facts
        self.model = model
        self.history = []
        self.last_examples = []

    def messages_for(self, user_text: str) -> list:
        self.last_examples = self.retriever.search(user_text) if self.retriever else []
        msgs = [{"role": "system", "content": build_system_prompt(self.facts, self.last_examples)}]
        msgs += self.history[-MAX_HISTORY:]
        msgs.append({"role": "user", "content": user_text})
        return msgs

    def reply(self, user_text: str) -> str:
        msgs = self.messages_for(user_text)
        out = []
        print("هو: ", end="", flush=True)
        for piece in chat_stream(msgs, self.model):
            out.append(piece)
            print(piece, end="", flush=True)
        print()
        answer = "".join(out).strip()
        self.history.append({"role": "user", "content": user_text})
        self.history.append({"role": "assistant", "content": answer})
        return answer


HELP = """الأوامر:
  /مسح              يمسح الكلام القديم ويبدأ من الأول
  /حفظ <كلام>       يضيف حقيقة عنك ويتحفظ في bot_memory.json
  /ذاكرة            يعرض الحقائق المحفوظة
  /امثلة            يوريك أمثلة الداتا اللي اتجابت للسؤال الأخير
  /موديل [tag]      يعرض أو يغيّر الموديل (مثال: /موديل qwen2.5:7b-instruct)
  /مساعدة           الأمر ده
  /خروج             يقفل"""


def run_self_test(files: list) -> int:
    """فحص سريع من غير Ollama: داتا، بحث، برومبت، ذاكرة."""
    print("== فحص سريع ==")
    if not files:
        print("✗ مفيش ملفات داتا. حط ملفات الداتا في مجلد data جنب السكربت، أو استخدم --data.")
        return 1
    print("✓ ملفات الداتا:", len(files))
    t0 = time.time()
    ret, n_core, n_bulk = build_retriever(files)
    print("✓ الفهرس:", len(ret.pairs), "زوج (أساس %d + مولّد %d) في %.1f ثانية"
          % (n_core, n_bulk, time.time() - t0))
    ok = True
    for q in ["ازيك", "قولي نكتة", "بتحب الكورة", "وحشة", "انت مين", "انا زهقان"]:
        t0 = time.time()
        res = ret.search(q)
        ms = (time.time() - t0) * 1000
        print("  > %-14s %5.0f مللي → %s" % (q, ms, [a for _, _, a in res] or "مفيش مثال"))
        if not res and q in ("ازيك", "قولي نكتة"):
            ok = False
    facts = load_memory()
    msgs = [{"role": "system", "content": build_system_prompt(facts, ret.search("وحشة"))},
            {"role": "user", "content": "وحشة"}]
    total = sum(len(m["content"]) for m in msgs)
    print("✓ البرومبت اتبنى: %d حرف، رسايل: %s" % (total, [m["role"] for m in msgs]))
    payload = {"model": DEFAULT_MODEL, "messages": msgs, "stream": True,
               "options": {"temperature": TEMPERATURE, "num_predict": NUM_PREDICT}}
    blob = json.dumps(payload, ensure_ascii=False)
    print("✓ شكل الطلب لـ /api/chat سليم: %d بايت، فيه model/messages/options" % len(blob.encode("utf-8")))
    print("✓ الذاكرة:", len(facts), "حقيقة في", MEMORY_FILE)
    print("\nالخلاصة:", "كله تمام. شغّل من غير --test عشان تكلم البوت." if ok else "في حاجة محتاجة نظرة.")
    return 0 if ok else 1


def main() -> int:
    setup_console()
    ap = argparse.ArgumentParser(description="بوت مصري محلي على Ollama")
    ap.add_argument("--model", default=DEFAULT_MODEL, help="موديل Ollama (افتراضي %s)" % DEFAULT_MODEL)
    ap.add_argument("--data", default=None, help="مجلد أو ملف الداتا")
    ap.add_argument("--test", action="store_true", help="فحص سريع من غير Ollama")
    ap.add_argument("--no-data", action="store_true", help="من غير داتا خالص")
    args = ap.parse_args()

    files = [] if args.no_data else find_data_files(args.data)
    if args.test:
        return run_self_test(files)

    ret = None
    if not files:
        print("⚠️ مفيش داتا. البوت هيكلمك من غير أمثلة نبرة (هيشتغل، بس أقل شبه بكلامك).")
        print("   حط ملفات الريبو في مجلد data جنب السكربت، أو: python bot_local.py --data \"G:\\programming\\ai\\data\"\n")
    else:
        print("بقرا الداتا...")
        t0 = time.time()
        ret, n_core, n_bulk = build_retriever(files)
        print("✓ %d زوج (%d من الأساس + %d من المولّد) في %.1f ثانية"
              % (len(ret.pairs), n_core, n_bulk, time.time() - t0))
    facts = load_memory()
    bot = Bot(ret, facts, args.model)

    try:
        check_ollama(args.model)
    except OllamaDown as e:
        print("\n⚠️ " + str(e) + "\n")
        return 1
    except OllamaError as e:
        print("\n⚠️ " + str(e) + "\n")
        return 1

    print("✓ Ollama شغال، الموديل:", args.model)
    if facts:
        print("✓ فاكر عنك %d حاجة (اكتب /ذاكرة تشوفها)" % len(facts))
    print("اكتب رسالتك، أو /مساعدة للأوامر، أو /خروج.\n")

    while True:
        try:
            text = input("انت: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nسلام، نتكلم بعدين")
            return 0
        if not text:
            continue
        if text in ("/خروج", "/exit", "/quit"):
            print("سلام، نتكلم بعدين")
            return 0
        if text in ("/مساعدة", "/help"):
            print(HELP)
            continue
        if text == "/مسح":
            bot.history.clear()
            print("(ابتدينا من الأول)")
            continue
        if text == "/ذاكرة":
            print("\n".join(" - " + f for f in bot.facts) or "(مفيش حاجة محفوظة)")
            continue
        if text.startswith("/حفظ"):
            fact = text[4:].strip()
            if fact and fact not in bot.facts:
                bot.facts.append(fact)
                save_memory(bot.facts)
                print("(اتحفظ في %s)" % MEMORY_FILE.name)
            else:
                print("(مفيش حاجة جديدة)")
            continue
        if text == "/امثلة":
            if not bot.last_examples:
                print("(لسه مفيش سؤال، أو مفيش مثال قريب)")
            for s, q, a in bot.last_examples:
                print("  %.1f | %s → %s" % (s, q, a))
            continue
        if text.startswith("/موديل"):
            parts = text.split(None, 1)
            if len(parts) == 1:
                print("الموديل الحالي:", bot.model, "| الترقية:", UPGRADE_MODEL)
            else:
                bot.model = parts[1].strip()
                try:
                    check_ollama(bot.model)
                    print("(الموديل بقى", bot.model + ")")
                except (OllamaDown, OllamaError) as e:
                    print("⚠️", e)
            continue

        try:
            bot.reply(text)
        except OllamaDown as e:
            print("\n⚠️ " + str(e) + "\n")
            return 1
        except OllamaError as e:
            print("\n⚠️ " + str(e) + "\n")
        except KeyboardInterrupt:
            print("\n(وقفنا الرد)")
        print()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nسلام")
        sys.exit(0)
