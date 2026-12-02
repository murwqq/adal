"""Обмен вопросами с Moodle в формате Moodle XML.

Экспорт: один верный ответ и несколько (multichoice), число (numerical), короткий ответ
(shortanswer), соответствие (matching), порядок (ordering, Moodle 4.5+).
Импорт: те же типы и категории (из них берётся тема). Файл приходит от пользователя,
поэтому парсер не загружает DTD, внешние сущности и сеть."""
import html
import re
from decimal import Decimal

from lxml import etree

INLINE = re.compile(r"(?<!\$)\$(?!\$)(.+?)(?<!\$)\$(?!\$)", re.S)
DISPLAY = re.compile(r"\$\$(.+?)\$\$", re.S)
TAG = re.compile(r"<[^>]+>")


# ---------- Экспорт ----------

def _to_moodle_text(text: str) -> str:
    """Наш текст с формулами $…$ → HTML для Moodle с формулами \\(…\\) и \\[…\\]."""
    escaped = html.escape(text or "", quote=False)
    escaped = DISPLAY.sub(lambda m: "\\[" + m.group(1) + "\\]", escaped)
    escaped = INLINE.sub(lambda m: "\\(" + m.group(1) + "\\)", escaped)
    return escaped.replace("\n", "<br>")


def _text(parent, tag, value, fmt="html"):
    el = etree.SubElement(parent, tag, format=fmt) if fmt else etree.SubElement(parent, tag)
    t = etree.SubElement(el, "text")
    t.text = etree.CDATA(value) if fmt == "html" else value
    return el


def export_questions(questions) -> bytes:
    quiz = etree.Element("quiz")
    topic = None
    for q in questions:
        if q.topic != topic:
            topic = q.topic
            cat = etree.SubElement(quiz, "question", type="category")
            c = etree.SubElement(cat, "category")
            etree.SubElement(c, "text").text = "$course$/" + (q.subject.name if q.subject_id else "Адал") + (
                "/" + topic if topic else "")
        kind = q.kind
        mtype = {"single": "multichoice", "multiple": "multichoice", "number": "numerical",
                 "text": "shortanswer", "match": "matching", "order": "ordering"}[kind]
        el = etree.SubElement(quiz, "question", type=mtype)
        name = etree.SubElement(el, "name")
        etree.SubElement(name, "text").text = re.sub(r"\s+", " ", TAG.sub("", q.text))[:60]
        _text(el, "questiontext", _to_moodle_text(q.text))
        etree.SubElement(el, "defaultgrade").text = "1"
        choices = list(q.choices.all())
        if kind in ("single", "multiple"):
            etree.SubElement(el, "single").text = "true" if kind == "single" else "false"
            etree.SubElement(el, "shuffleanswers").text = "true"
            etree.SubElement(el, "answernumbering").text = "abc"
            right = [c for c in choices if c.is_correct] or [None]
            for c in choices:
                if kind == "single":
                    fraction = "100" if c.is_correct else "0"
                else:
                    fraction = (f"{100 / len(right):.5f}".rstrip("0").rstrip(".") if c.is_correct
                                else f"{-100 / max(1, len(choices) - len(right)):.5f}".rstrip("0").rstrip("."))
                a = _text(el, "answer", _to_moodle_text(c.text))
                a.set("fraction", fraction)
        elif kind == "number":
            a = _text(el, "answer", format(q.numeric_answer.normalize(), "f"), fmt="moodle_auto_format")
            a.set("fraction", "100")
            etree.SubElement(a, "tolerance").text = format((q.numeric_tolerance or Decimal(0)).normalize(), "f")
        elif kind == "text":
            etree.SubElement(el, "usecase").text = "0"
            for c in choices:
                a = _text(el, "answer", c.text, fmt="moodle_auto_format")
                a.set("fraction", "100")
        elif kind == "match":
            etree.SubElement(el, "shuffleanswers").text = "true"
            for c in choices:
                sub = _text(el, "subquestion", _to_moodle_text(c.text))
                ans = etree.SubElement(sub, "answer")
                etree.SubElement(ans, "text").text = c.match
        elif kind == "order":
            etree.SubElement(el, "layouttype").text = "VERTICAL"
            etree.SubElement(el, "selecttype").text = "ALL"
            etree.SubElement(el, "gradingtype").text = "ABSOLUTE_POSITION"
            for i, c in enumerate(sorted(choices, key=lambda c: (c.position, c.id)), start=1):
                a = _text(el, "answer", _to_moodle_text(c.text))
                a.set("fraction", str(i))
    return etree.tostring(quiz, xml_declaration=True, encoding="UTF-8", pretty_print=True)


# ---------- Импорт ----------

class MoodleError(ValueError):
    pass


def _from_moodle_text(value: str) -> str:
    """HTML из Moodle → наш текст: без тегов, формулы \\(…\\) → $…$."""
    value = value or ""
    value = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>", "\n", value)
    value = TAG.sub("", value)
    value = html.unescape(value)
    value = re.sub(r"\\\[(.+?)\\\]", lambda m: "$$" + m.group(1) + "$$", value, flags=re.S)
    value = re.sub(r"\\\((.+?)\\\)", lambda m: "$" + m.group(1) + "$", value, flags=re.S)
    lines = [ln.strip() for ln in value.splitlines()]
    return "\n".join(ln for ln in lines if ln).strip()


def _child_text(el, path) -> str:
    found = el.find(path)
    return (found.text or "") if found is not None else ""


def parse(data: bytes) -> list[dict]:
    """Возвращает вопросы: {kind, text, topic, choices: [(текст, верный)], matches, numeric, tolerance}."""
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)
    try:
        root = etree.fromstring(data, parser)
    except etree.XMLSyntaxError as exc:
        raise MoodleError(str(exc)) from exc
    if root.tag != "quiz":
        raise MoodleError("Это не файл Moodle XML: нет элемента <quiz>")
    items, topic, skipped = [], "", 0
    for q in root.findall("question"):
        qtype = q.get("type", "")
        if qtype == "category":
            path = _child_text(q, "category/text").strip()
            topic = path.split("/")[-1].strip() if path else ""
            if topic.startswith("$"):
                topic = ""
            continue
        text = _from_moodle_text(_child_text(q, "questiontext/text"))
        answers = q.findall("answer")
        item = {"text": text, "topic": topic[:150], "choices": [], "matches": [], "numeric": None,
                "tolerance": Decimal(0)}
        if qtype == "multichoice":
            single = _child_text(q, "single").strip().lower() != "false"
            item["kind"] = "single" if single else "multiple"
            for a in answers:
                fraction = float(a.get("fraction", "0") or 0)
                item["choices"].append((_from_moodle_text(_child_text(a, "text")), fraction > 0))
            if single:  # в Moodle бывают частичные баллы; верным считаем лучший вариант
                best = max(range(len(answers)), key=lambda i: float(answers[i].get("fraction", "0") or 0), default=None)
                item["choices"] = [(t, i == best) for i, (t, _ok) in enumerate(item["choices"])]
        elif qtype == "truefalse":
            item["kind"] = "single"
            for a in answers:
                label = _child_text(a, "text").strip().lower()
                label = {"true": "Верно", "false": "Неверно"}.get(label, label)
                item["choices"].append((label, float(a.get("fraction", "0") or 0) > 0))
        elif qtype == "numerical":
            item["kind"] = "number"
            right = next((a for a in answers if float(a.get("fraction", "0") or 0) >= 100), answers[0] if answers else None)
            if right is None:
                skipped += 1
                continue
            try:
                item["numeric"] = Decimal(_child_text(right, "text").strip().replace(",", "."))
                item["tolerance"] = Decimal((_child_text(right, "tolerance") or "0").strip().replace(",", ".") or "0")
            except ArithmeticError:
                skipped += 1
                continue
        elif qtype == "shortanswer":
            item["kind"] = "text"
            item["choices"] = [(_from_moodle_text(_child_text(a, "text")), True) for a in answers
                               if float(a.get("fraction", "0") or 0) >= 100]
        elif qtype == "matching":
            item["kind"] = "match"
            for sub in q.findall("subquestion"):
                left = _from_moodle_text(_child_text(sub, "text"))
                right = _from_moodle_text(_child_text(sub, "answer/text"))
                if left and right:
                    item["choices"].append((left, True))
                    item["matches"].append(right)
        elif qtype == "ordering":
            item["kind"] = "order"
            ordered = sorted(answers, key=lambda a: float(a.get("fraction", "0") or 0))
            item["choices"] = [(_from_moodle_text(_child_text(a, "text")), True) for a in ordered]
        else:
            skipped += 1
            continue
        items.append(item)
    return items
