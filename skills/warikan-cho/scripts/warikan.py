#!/usr/bin/env python3
"""割り勘帳の道具。Python 3.8以上の標準機能だけで動き、通信はしない。

  python3 warikan.py check  帳.json
  python3 warikan.py tap    帳.json -o タップ画面.html [--resume 結果.txt]
  python3 warikan.py seisan 帳.json 結果.txt -o 精算ページ.html
  python3 warikan.py write  帳.json 結果.txt -o 帳-02.json          画面の状態を全部書き込んだ、新しい帳を作る
  python3 warikan.py check  帳-02.json --before 帳.json 結果.txt    書き込んだ後に、帳で直した所を見せる

帳.json の書き方は SKILL.md。うまくいけば終了コード0、確かめることがあれば1で、ページは作らない。
"""
import argparse
import datetime
import html
import json
import math
import re
import secrets
import sys
import unicodedata
import zlib
from fractions import Fraction
from pathlib import Path

ASSETS = Path(__file__).resolve().parent.parent / "assets"
PARTS = 60  # 1円を60等分した整数で持つ。1〜6組のどの等分も誤差なく表せる
EVERY = "全員"
ALL_RATES = "全部"  # 税率の混ざる伝票で、全部の品にかかる割引・サービス料の印
EXACT = 2 ** 53 // 4  # 画面（JavaScript）が正確に扱える整数は 2の53乗まで。途中の足し引きでも超えないよう、4分の1で止める


class Problem(Exception):
    """使う人に確かめることがあるときの知らせ"""


def yen(n):
    return f"{n:,}円"


# ---- 読み込みと点検 ----
# 見えない文字。名前を比べるときだけ除く（表示は変えない。絵文字のつなぎ目にも使われるため）
UNSEEN = "[" + "".join(f"{chr(a)}-{chr(b)}" for a, b in (
    (0x00, 0x08), (0x0e, 0x1b), (0x7f, 0x84), (0x86, 0x9f), (0xad, 0xad), (0x34f, 0x34f), (0x61c, 0x61c), (0x115f, 0x1160), (0x17b4, 0x17b5), (0x180b, 0x180f), (0x200b, 0x200f),
    (0x202a, 0x202e), (0x2060, 0x206f), (0x2800, 0x2800), (0x3164, 0x3164), (0xfe00, 0xfe0f), (0xfeff, 0xfeff), (0xffa0, 0xffa0), (0xfff0, 0xfffb), (0x1d173, 0x1d17a), (0xe0000, 0xe0fff))) + "]"
# 番号らしい字の並び。画面（tap.html）でも同じ式を使うので、PythonとJavaScriptの両方で通じる書き方だけにする
DASH = "(?<=[0-9A-Za-z)]) ?[‐-―−ー~〜・._/|\\\\] ?(?=[0-9A-Za-z(])"  # 区切りの字は - にそろえてから探す
DAY = "(?<![0-9])(?:19|20)[0-9]{2}[-/年][01]?[0-9][-/月][0-3]?[0-9]日?(?![0-9])"  # 日付は番号ではない
GAP = "(?<=[々〇ぁ-ヿ一-鿿]) +(?=[々〇ぁ-ヿ一-鿿])|様"  # 「会 員 番 号」「会員様番号」も、同じ言葉として見る
OWNER = "(?:会員証?|メンバー|カード|クレジット|電話|携帯|登録|口座|顧客|お客様?|ポイント|予約|インボイス|暗証)"
SECRET = "|".join((
    # 番号の欄だと分かる言葉：後ろに何が書いてあっても止める
    OWNER + "[ の・]?(?:番号|コード|ナンバー|(?:no|id|number)(?![a-z]+(?![a-z0-9]))|#)|マイナンバー",
    "(?<![a-z])(?:member(?:ship)?|card|account|customer|phone|invoice)[ ._-]?(?:no|id|number|code|#)(?![a-z])|(?<![a-z])(?:tel|fax) ?[.:]|☎",
    "(?:下|末尾)の? ?[4四] ?(?:桁|けた|ケタ)",
    # 言葉が無くても番号だと分かる数字：10桁以上、伏せ字のカード、電話や会員のすぐ後の4桁以上
    "[0-9](?:[- ()]{0,3}[0-9]){9,}",
    "[*x●•]{4}[- ]{0,2}[0-9]{2,4}",
    "(?:番号|(?<![a-z])(?:tel|fax|phone)|" + OWNER + ")[^0-9]{0,8}(?!(?:19|20)[0-9]{2}(?![- ()]{0,2}[0-9]))[0-9](?:[- ()]{0,2}[0-9]){3,}(?![0-9,]*(?:円|年|ml|g|kg|個|人|名|%))",
    "(?:会員|カード|口座|登録) ?: ?[a-z]+[ _-]?[0-9](?![0-9,]*円)"))

WORDS = "^(?:全員|全部の組|品ごとに違う|未選択|未設定|組を選ぶ|[0-9]組で(?:割る|等分))$"  # 画面の決まった言葉。名前に使うと、見分けがつかない


def key(name):
    """名前を比べるための形。見た目が同じ名前は、同じ形になる"""
    return " ".join(unicodedata.normalize("NFC", re.sub(UNSEEN, "", str(name))).split())


def secret(s):
    s = re.sub(DASH, "-", re.sub(GAP, "", re.sub(UNSEEN, "", unicodedata.normalize("NFKC", s))))
    return re.search(SECRET, re.sub(DAY, "日", s), re.I)


def reserved(name):
    return re.search(WORDS, unicodedata.normalize("NFKC", key(name)))


def hide(value):
    """知らせに出す文。番号らしい字が入っていたら伏せる"""
    s = str(value)
    if not secret(s):
        return s
    return re.sub("(番号|コード|ナンバー|桁|けた|ケタ|☎|[:#●]).*", r"\1●●", re.sub("[0-9A-Za-z]", "●", re.sub(GAP, "", unicodedata.normalize("NFKC", s))))


def text(value, what, old=False):
    """old：画面を作ったときの帳。点検をゆるめ、読めるものは読む"""
    if old:
        value = str(value if value is not None else "")
    elif value is not None and not isinstance(value, str):
        raise Problem(f"{what}は、文字で書いてください（\"…\" で囲む）。")
    s = " ".join((value or "").split())
    if not (s if old else key(s)):
        raise Problem(f"{what}が空か、見えない文字だけです。")
    if not old and secret(s):
        raise Problem(f"{what}に、電話番号・会員番号・カード番号・登録番号のような字があります。番号を消してください：{hide(s)}")
    return s


def listed(d, k, what, old=False):
    v = d.get(k)
    if k not in d or (old and not v):
        return []
    if not isinstance(v, list) and not old:
        raise Problem(f"{what}（{k}）は、[ ] の一覧で書いてください。無ければ、{k} ごと省きます。")
    return v


def rate_of(d, what, marks=(), old=False):
    v = d.get("rate")
    if old or "rate" not in d:
        return "" if v in (None, ALL_RATES) else str(v)
    if v in marks:
        return ""
    if isinstance(v, bool) or not re.fullmatch(r"[0-9]{1,2}(\.[0-9]+)?", str(v)):
        raise Problem(f"{what}の税率（rate）は、\"8\" \"10\" \"0\" のように書いてください。")
    return str(v)


def whole(value, what):
    number = isinstance(value, (int, float)) and not isinstance(value, bool)
    if not number or not abs(value) <= 99_999_999 or value != int(value):  # 桁の多すぎる整数や NaN も、ここで止まる
        shown = hide(repr(value))
        raise Problem(f"{what}は、99,999,999までの整数で書いてください（いまの値：{shown if len(shown) <= 30 else shown[:30] + '…'}）。")
    return int(value)


def count(value, what):
    n = whole(value, what)
    if not 1 <= n <= 99:
        raise Problem(f"{what}は1から99で書いてください。")
    return n


def known(d, keys, what):
    if not isinstance(d, dict):
        raise Problem(f"{what}の書き方が違います。")
    extra = [k for k in d if k not in keys]
    if extra:
        raise Problem(f"{what}に知らない項目があります：{'、'.join(map(str, extra))}")


def unique(names, what):
    keys = [key(n) for n in names]
    twice = [n for n, k in zip(names, keys) if keys.count(k) > 1]
    if twice:
        raise Problem(f"{what}が重なっています：{'、'.join(dict.fromkeys(twice))}。見た目で区別がつく名前にしてください。")


def same_name(families, people):
    """組と同じ名前の、ほかの組の人の名前。1人だけの組は、組と人が同じ名前でよい"""
    group = {key(g["name"]): g["id"] for g in families}
    return next((p["name"] for p in people if group.get(key(p["name"]), p["fam"]) != p["fam"]), None)


def check_names(families, people):
    unique([g["name"] for g in families], "組の名前")
    unique([p["name"] for p in people], "人の名前")
    word = next((x["name"] for x in [*families, *people] if reserved(x["name"])), None)
    if word:
        raise Problem(f"「{word}」は、画面で決まった意味に使う言葉なので、人や組の名前に使えません。")
    clash = same_name(families, people)
    if clash:
        raise Problem(f"組と、ほかの組の人が同じ名前です：{clash}。どちらのことか分かる名前にしてください。")


def read_file(path, what):
    try:
        return Path(path).read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        raise Problem(f"{what}の文字コードが違います。UTF-8 で保存し直してください：{path}")
    except OSError as e:
        raise Problem(f"{what}を読めません：{e}")


def once(pairs):
    """JSONの { } を1つ読む。同じ項目が2回あると、片方が黙って消えるので止める"""
    names = [k for k, _ in pairs]
    twice = [k for k in dict.fromkeys(names) if names.count(k) > 1]
    if twice:
        raise Problem(f"帳の同じ {{ }} の中に、同じ項目が2回あります：{'、'.join(map(hide, twice))}。どちらが正しいか確かめて、1つにしてください。")
    return dict(pairs)


def read_book(path):
    try:
        return json.loads(read_file(path, "帳のファイル"), object_pairs_hook=once)
    except ValueError as e:
        raise Problem(f"帳のファイルを読めません（JSONの書き方）：{e}")


def first_rate(x):
    return str(x.get("rate") or "")


def stamp_of(book):
    """帳のid。中身から決まる"""
    return f"{zlib.crc32(json.dumps({k: v for k, v in book.items() if k != 'id'}, ensure_ascii=False, sort_keys=True).encode()):08x}"


HOW_TO_TAX = f"""品に税率（rate）を書いた伝票では、税・割引・料金の行（extras）に、次の項目が要ります。下の行に書き足してください。レシートで分からなければ、使う人に聞いてください。
　税の行：{{"rate": "8", "tax": true}}（rate は、その税の税率。税率ごとに行を分ける）
　税でない行：{{"rate": "{ALL_RATES}", "tax": false, "before_tax": true}}
　　rate は、かかる品の税率（"8" "10" "0"）。全部の品にかかるなら "{ALL_RATES}"
　　before_tax は、税の前か後か。足し引きしてから税を計算していれば true、税を計算した後に足し引きしていれば false"""


def lacking(x, r):
    """税率を書く伝票の、税・割引などの行に足りない項目。どの品にかかるか、税か、税の前か後かを、道具は推測しない"""
    tax = r.get("tax")
    if tax and "before_tax" in r:
        return "税の行です。before_tax を消してください"
    need = [] if "rate" in r and (x["rate"] or not tax) else ["rate（税率ごとに。全部の品にまとめて1行の税は書けません）" if tax else "rate"]
    need += (["tax", "before_tax（税でない行だけ）"] if "before_tax" not in r else ["tax"]) if tax is None else [] if tax or "before_tax" in r else ["before_tax"]
    return "、".join(need) + "を書き足す" if need else ""


def build(raw, old=False):
    """帳を点検して、計算に使う形にする。
    old：write で読む、画面を作ったときの帳。まちがいや、今の点検に合わない所があるから直すので、点検をゆるめる"""
    known(raw, ("written", "title", "date", "groups", "shared_people", "slips"), "帳")
    edition = raw.get("written")  # 画面の状態を書き込んだ帳の、版の印。この帳は、人の名簿も食べた人も、書いてあるとおりに読む
    done = "written" in raw
    if done and not (isinstance(edition, str) and re.fullmatch("[0-9a-f]{8}", edition)):
        raise Problem("written は、write が付ける版の印です。変えたり、自分で書いたりしないでください。帳は write で作り直してください。")
    title, date = text(raw.get("title"), "題名", old), str(raw.get("date") or "")
    if not old:
        try:
            if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", date):
                raise ValueError
            datetime.date(*map(int, date.split("-")))
        except ValueError:
            raise Problem(f"日付（date）「{hide(date)}」は、カレンダーにある日を 2026-08-10 の形で書いてください。レシートの日付を見直してください。")

    rows = raw.get("groups") or []
    if not isinstance(rows, list) or not 2 <= len(rows) <= 6:
        raise Problem("割る組は2〜6にしてください。")
    groups, members = [], []
    for n, g in enumerate(rows, 1):
        known(g, ("name", "people"), f"{n}つ目の組")
        groups.append({"id": f"g{n}", "name": text(g.get("name"), f"{n}つ目の組の名前", old)})
        members.append([text(p, "人の名前", old) for p in listed(g, "people", f"組「{groups[-1]['name']}」の人", old)])
    shared = [text(p, "人の名前", old) for p in listed(raw, "shared_people", "お金をもらわない人", old)]
    if not done and (any(members) or shared):  # 人の書かれていない組は、組の名前の1人とみなす
        members = [m or [g["name"]] for m, g in zip(members, groups)]
    pairs = [(p, g["id"]) for g, m in zip(groups, members) for p in m] + [(p, "*") for p in shared]
    people = [{"id": f"p{n:02}", "name": p, "fam": g} for n, (p, g) in enumerate(pairs, 1)]
    if not old:
        check_names(groups, people)
    group_id = {key(g["name"]): g["id"] for g in groups}
    who_id = {**group_id, **{key(p["name"]): p["id"] for p in people}}

    def payer_of(d, base, what):
        """会計した組。書いていないときだけ base を使う（空や null は、読めなかった印かもしれない）"""
        who = d["payer"] if "payer" in d and not (old and not d["payer"]) else base
        if who is None or not key(who):
            raise Problem(f"{what}：会計した組（payer）が空です。使う人に確かめてください。")
        if not isinstance(who, str) or key(who) not in group_id:
            raise Problem(f"{what}：会計した組が、割る組の中にありません（{hide(who)}）。")
        return who

    def eater(w, what):
        """食べた人の名前 → id。{"group": 名前} は、人を決めずに組で選んだ印（組と人が同じ名前のとき）"""
        grouped = isinstance(w, dict) and list(w) == ["group"]
        name = w["group"] if grouped else w
        i = (group_id if grouped else who_id).get(key(name)) if isinstance(name, str) else None
        if not i:
            raise Problem(f"{what}：食べた人が名簿にありません：{hide(name)}")
        return i

    slips = raw.get("slips") or []
    if not isinstance(slips, list) or not slips:
        raise Problem("伝票がありません。")
    for n, s in enumerate(slips, 1):
        known(s, ("no", "shop", "payer", "paid", "items", "extras", "even_discounts"), f"{n}つ目の伝票")
    shops = [text(s.get("shop"), "店の名前", old) for s in slips]
    labels = [f"{s}（{shops[:i + 1].count(s)}枚目）" if shops.count(s) > 1 else s for i, s in enumerate(shops)]
    if old and len(set(labels)) < len(labels):
        raise Problem("店の名前が重なっています。")
    if not old:
        unique(labels, "店の名前")
    items, extras, paid, picks, marks, taxes, lacks, unsure = [], {}, {}, {}, {}, [], [], set()  # marks：行のid → 目印（no）。taxes：税・割引などの行と、帳に書いてある中身。lacks：書き足してもらう所。unsure：会計を確かめていない行と伝票（old のときだけ）
    for slip, label in zip(slips, labels):
        if slip.get("paid") is None:
            raise Problem(f"{label}：支払額（paid）がありません。使う人に確かめてください。")
        paid[label] = whole(slip["paid"], f"{label}の支払額")
        base = payer_of(slip, None, label) if slip.get("payer") or ("payer" in slip and not old) else None
        if old and "payer" in slip and not slip["payer"]:
            unsure.add(label)
        extras[label] = []
        for x in listed(slip, "extras", f"{label}の税・割引など", old):
            known(x, ("name", "amount", "rate", "tax", "before_tax"), f"{label}の税・割引など")
            for k in ("tax", "before_tax"):
                if not old and k in x and not isinstance(x[k], bool):
                    raise Problem(f"{label}の税・割引など：{k} は、true か false で書いてください。")
            name = text(x.get("name"), f"{label}の税・割引などの名前", old)
            what = f"{label}「{name}」"
            extras[label].append({"name": name, "amount": whole(x.get("amount"), what), "rate": rate_of(x, what, (ALL_RATES,), old)})
            taxes.append((extras[label][-1], label, x))
        rows = listed(slip, "items", f"{label}の品目", old)
        if not rows:
            raise Problem(f"{label}：品目がありません。")
        for x in rows:
            known(x, ("no", "name", "price", "qty", "payer", "rate", "eaten"), f"{label}の品目")
            name = text(x.get("name"), f"{label}の品名", old)
            what = f"{label}「{name}」"
            who = payer_of(x, base, what)
            it = {"id": f"i{len(items) + 1:02}", "shop": label, "name": name, "price": whole(x.get("price"), f"{what}の単価"),
                  "qty": count(x.get("qty", 1), f"{what}の個数"), "payer": group_id[key(who)], "rate": rate_of(x, what, (), old)}
            items.append(it)
            if old and "payer" in x and not x["payer"]:
                unsure.add(it["id"])
            eaten = listed(x, "eaten", f"{what}の食べた人", old)
            if done and "eaten" in x and len(eaten) != it["qty"]:
                raise Problem(f"{what}：個数は{it['qty']}個ですが、食べた人（eaten）は{len(eaten)}個分です。どれがだれの分か使う人に聞いて、1個ずつ{it['qty']}個分を書いてください（まだ決まらない1個は [] ）。")
            if len(eaten) > it["qty"] or not all(isinstance(u, list) for u in eaten):
                raise Problem(f"{what}：eaten は、1個ごとの名前の一覧を、個数以内で書いてください。")
            for n, names in enumerate(eaten, 1):
                if names:
                    everyone = any(isinstance(w, str) and key(w) == EVERY for w in names)
                    ids = [eater(w, what) for w in names if not isinstance(w, str) or key(w) != EVERY]
                    picks[f"{it['id']}_{n}"] = [g["id"] for g in groups] if everyone else list(dict.fromkeys(ids))
            marks[it["id"]] = x.get("no")
        mine = [it for it in items if it["shop"] == label]
        split = any(it["payer"] != group_id.get(key(base)) for it in mine)
        if not old and any(x["rate"] for x in mine + extras[label]):
            lacks += [(f"{label}「{x['name']}」{yen(x['amount'])}", need) for x, where, r in taxes if where == label for need in [lacking(x, r)] if need]
        for x in listed(slip, "even_discounts", f"{label}の均等に引く割引", old):  # 税の後に、全部の組で均等に引く。品目の最後に置き、税も選択も受けない
            known(x, ("no", "name", "amount", "payer"), f"{label}の均等に引く割引")
            name = text(x.get("name"), f"{label}の均等に引く割引の名前", old)
            amount = whole(x.get("amount"), f"{label}「{name}」")
            if amount >= 0:
                raise Problem(f"{label}「{name}」：均等に引く割引は、マイナスの額で書いてください。")
            if split and "payer" not in x and not old:
                raise Problem(f"{label}「{name}」：会計した組が品ごとに違う伝票です。この割引が、どの組の会計から引かれたかを使う人に聞いて、payer に書いてください。")
            it = {"id": f"i{len(items) + 1:02}", "shop": label, "name": name, "price": amount, "qty": 1, "payer": group_id[key(payer_of(x, base, f"{label}「{name}」"))], "rate": "", "flat": True}
            items.append(it)
            picks[f"{it['id']}_1"] = [g["id"] for g in groups]
            if old and (split if "payer" not in x else not x["payer"]):
                unsure.add(it["id"])
            marks[it["id"]] = x.get("no")
    if lacks:
        raise Problem(HOW_TO_TAX + "\n" + "\n".join(f"・{what}：{need}" for what, need in lacks))
    book = {"title": title, "date": date, "families": groups, "people": people, "items": items, "extras": extras, "paid": paid}
    book["picks"] = picks  # 先に聞いた分も帳の中身。ここが変わったら別の帳として扱う
    if done:
        book["edition"] = edition  # write のたびに別の帳。直して前と同じ中身に戻っても、前の画面の結果や、端末に残った分を使わない
    book["id"] = stamp_of(book)
    # ここから下は帳のidに入れない。前の版の画面から戻った結果も、そのまま読めるようにするため
    if not done:  # 最初に公開した版は、税率の数字の 0 を「なし」と読んでいた。その版の画面の結果も、同じ帳のものと分かるようにする
        goods = iter([x for s in slips for x in s["items"]])
        book["first_id"] = stamp_of({**book, "items": [it if it.get("flat") else {**it, "rate": first_rate(next(goods))} for it in items],
                                     "extras": {k: [{**x, "rate": first_rate(r)} for x, where, r in taxes if where == k] for k in extras}})
    book["expected"] = sum(paid.values())
    book["slips"] = [{"label": a, "shop": b, "no": s.get("no"), "payer": s.get("payer")} for a, b, s in zip(labels, shops, slips)]
    book["marks"], book["unsure"] = marks, unsure
    for x, _, r in taxes:
        x.update({k: r[k] for k in ("tax", "before_tax") if isinstance(r.get(k), bool)})
    for what, nos in (("伝票", [s["no"] for s in book["slips"]]), ("品", list(marks.values()))):
        nos = [n for n in nos if n is not None]
        if len(set(map(repr, nos))) < len(nos):
            raise Problem(f"同じ目印（no）の{what}が2つあります。行を写して足したときは、足したほうの no を消してください。")
    return book


# ---- 計算 ----
def spread(prices, amount):
    """伝票全体にかかる税や割引を、1個ずつの値段の割合で割り振る。端数は、余りの大きい品から1円ずつ（同じなら先の品）"""
    base = sum(prices)
    if not amount:
        return [0] * len(prices)
    if base <= 0:
        raise Problem("税や割引を割り振る品の合計が0円以下です。")
    out = [p * amount // base for p in prices]
    order = sorted(range(len(prices)), key=lambda i: (-(prices[i] * amount % base), i))
    for i in order[: amount - sum(out)]:
        out[i] += 1
    return out


TOO_BIG = "金額が大きすぎて、画面で正確に計算できません。単価・税・割引の桁を、レシートで確かめてください。"


def price_units(items, extras):
    """各品目に amounts（1個ずつの、税や割引を入れた額）を付ける"""
    for it in items:
        it["amounts"] = [it["price"]] * it["qty"]
    for shop, rows in extras.items():
        rated = {x["rate"] for x in rows if x["rate"]}
        bare = [it["name"] for it in items if it["shop"] == shop and rated and not it["rate"] and not it.get("flat")]
        if bare:
            raise Problem(f"{shop}：税率（rate）の無い品があります：{'、'.join(bare)}。税のかからない品は \"0\" と書いてください。伝票の全部の品が同じ税率なら、品にも税の行にも rate は要りません。")
        for x in rows:
            mine = [it for it in items if it["shop"] == shop and not it.get("flat") and (not x["rate"] or it["rate"] == x["rate"])]
            if not mine:
                raise Problem(f"{shop}：「{x['name']}」（税率 {x['rate'] or 'なし'}）にあたる品がありません。")
            if max(abs(it["price"]) for it in mine) * abs(x["amount"]) > EXACT:
                raise Problem(TOO_BIG)
            try:
                adds = iter(spread([it["price"] for it in mine for _ in range(it["qty"])], x["amount"]))
            except Problem as e:
                raise Problem(f"{shop}：{e}")
            for it in mine:
                it["amounts"] = [a + next(adds) for a in it["amounts"]]
    if sum(abs(a) for it in items for a in it["amounts"]) * PARTS > EXACT:
        raise Problem(TOO_BIG)


def slip_sums(items):
    sums = {}
    for it in items:
        sums[it["shop"]] = sums.get(it["shop"], 0) + sum(it["amounts"])
    return sums


def tax_rows(book):
    """税率を書いた伝票の、税率ごとの (店, 税率, 税のかかる額, 帳に書いた税の行, 税の最小, 税の最大)。
    割引や料金は、税の前（before_tax）と書いてある物だけを、税のかかる額に入れる。
    税の最小と最大は、端数を 1個ごと・行ごと・税率ごと のどれかで、切り捨て・切り上げ・四捨五入したときに出る額の、両はし"""
    out = []
    for shop, rows in book["extras"].items():
        goods = [it for it in book["items"] if it["shop"] == shop and not it.get("flat")]
        units = [it for it in goods for _ in range(it["qty"])]
        prices = [it["price"] for it in units]
        total = {r: sum(it["price"] for it in units if it["rate"] == r) for r in dict.fromkeys(it["rate"] for it in goods)}
        for r, base in total.items():
            if not r:
                continue
            mine, rate = [n for n, it in enumerate(units) if it["rate"] == r], Fraction(r) / 100
            early, least, most = [0] * len(units), 0, 0  # early：税の前の割引・料金を、1個ずつに配った額。least と most：税率ごとに分けた額の両はし（割り切れないとき、店の端数の寄せ方でちがう）
            for x in rows:
                if not x["amount"] or not x.get("before_tax") or x["rate"] not in ("", r):
                    continue
                at = mine if x["rate"] else range(len(units))
                for n, a in zip(at, spread([prices[n] for n in at], x["amount"])):
                    early[n] += a
                part = {r: Fraction(x["amount"])} if x["rate"] else {k: Fraction(x["amount"] * v, sum(prices)) for k, v in total.items()}
                rest = [v for k, v in part.items() if k != r]  # ほかの税率を先に丸めて、残りをこの税率に寄せる店もある
                least += min(math.floor(part[r]), x["amount"] - sum(map(math.ceil, rest)))
                most += max(math.ceil(part[r]), x["amount"] - sum(map(math.floor, rest)))
            low, high = [], []
            for cut in {least, most}:  # 割引を、1つの行として計算する店・品に同じ割合で配ってから計算する店・この道具と同じ配り方の店
                ways = [[p * rate for p in [prices[n] for n in mine] + [cut]], [(prices[n] + early[n]) * rate for n in mine]]
                for each in ways + ([[prices[n] * (base + cut) * rate / base for n in mine]] if base else []):
                    low.append(sum(map(math.floor, each)))
                    high.append(sum(map(math.ceil, each)))
            out.append((shop, r, base + sum(early[n] for n in mine), [x for x in rows if x.get("tax") and x["rate"] == r], max(min(low), 0), max(*high, 0)))
    return out


def tax_table(rows):
    return "\n".join(f"　{shop}　{r}%対象 {yen(base)}　税 {yen(sum(x['amount'] for x in mine)) if mine else 'なし'}" for shop, r, base, mine, _, _ in rows)


def check_tax(book):
    """伝票ごと・税率ごとに、税の合計が、その税率の品に見合うか。税率・額・税の印の書き間違いに気づくため。税の行が1つでもある伝票なら、どの税率も見る"""
    table = tax_rows(book)
    for shop, r, base, mine, low, high in table:
        told = sum(x["amount"] for x in mine)
        wrote = "、".join(f"「{x['name']}」{yen(x['amount'])}" for x in mine) or "なし"
        if not any(x.get("tax") for x in book["extras"][shop]):
            continue
        if not float(r):
            if any(x["amount"] for x in mine):
                raise Problem(f"{shop}：税のかからない品（税率0）に、税 {wrote} が付いています。どの税率の品の分かをレシートで確かめて、rate を直してください。税でない物なら \"tax\": false に直してください。分からなければ、使う人に聞いてください。")
        elif not low <= told <= high:
            raise Problem(f"{shop}：税率{r}%の品の合計 {yen(base)} に対して、税が合いません（帳に書いた、この税率の税：{wrote}。合う税：{yen(low)}{'' if low == high else '〜' + yen(high)}）。税の行の税率・額・tax、割引や料金の before_tax（税の前なら true）、品ごとの税率を、レシートの「{r}%対象」の額と見くらべてください。同じ税を2回書いていないかも見てください。もう税込みで書かれている品なら、その品の rate を \"0\" にします。\n今の帳：\n" + tax_table([t for t in table if t[0] == shop]))


def check_paid(book):
    """帳がレシートと合うか：伝票ごとの合計と、税率ごとの税"""
    sums, bad = slip_sums(book["items"]), []
    for shop, paid in book["paid"].items():
        gap = sums.get(shop, 0) - paid
        if gap:
            bad.append(f"{shop}：品目の合計 {yen(sums.get(shop, 0))} が、支払額 {yen(paid)} より {yen(abs(gap))} {'多い' if gap > 0 else '少ない'}")
    if bad:
        raise Problem("レシートと合いません。数字を作って合わせず、読めない所を使う人に確かめてください。\n" + "\n".join(bad))
    check_tax(book)


def payers_of(book, pick):
    """食べた人 → 払う組。重複なしで数え、全部の組で持つ人（*）が1人でもいれば全部の組"""
    fam = {p["id"]: p["fam"] for p in book["people"]}
    fams = {fam.get(i, i) for i in pick}
    return [g["id"] for g in book["families"] if "*" in fams or g["id"] in fams]


def compute(book, picks):
    ids = [g["id"] for g in book["families"]]
    part, paid, left = [0] * len(ids), [0] * len(ids), []
    for it in book["items"]:
        for n, amount in enumerate(it["amounts"], 1):
            who = payers_of(book, picks.get(f"{it['id']}_{n}", []))
            if not who:
                left.append((it, n))
                continue
            paid[ids.index(it["payer"])] += amount
            for g in who:
                part[ids.index(g)] += amount * PARTS // len(who)
    # 端数：1円未満を切り捨て、足りない分を、切り捨てた端数の大きい組から1円ずつ足す（同じなら先に書いた組）
    owe = [p // PARTS for p in part]
    order = sorted(range(len(ids)), key=lambda i: (-(part[i] % PARTS), i))
    for i in order[: sum(part) // PARTS - sum(owe)]:
        owe[i] += 1
    # 受け渡し：いちばん多く受け取る組と、いちばん多く払う組を突き合わせる
    net, pay = [a - b for a, b in zip(paid, owe)], []
    while max(net) > 0:
        to, frm = net.index(max(net)), net.index(min(net))
        amount = min(net[to], -net[frm])
        net[to] -= amount
        net[frm] += amount
        pay.append((frm, to, amount))
    return {"owe": owe, "paid": paid, "part": part, "left": left, "pay": pay, "total": sum(paid)}


# ---- 「結果をコピー」の中身を読む ----
HEAD = re.compile(r"\[割り勘帳 v1 ([0-9a-f]{8})\]")
TAIL = re.compile(r"\[おわり (\d+) ([0-9a-f]{8})\]")
AGAIN = "タップ画面でもう一度「結果をコピー」を押して、全部を貼ってもらってください。"


def read_result(book, source, money=True):
    """結果を帳に重ねて (帳, 選択) を返す。切れている・別の帳・知らないidのどれかなら Problem。money：金額も確かめる"""
    lines = [unicodedata.normalize("NFC", x.strip()) for x in source.replace("\r", "\n").split("\n")]
    lines = [x for x in lines if x and not x.startswith("```")]
    heads = [i for i, x in enumerate(lines) if HEAD.fullmatch(x)]
    if not heads:
        raise Problem("割り勘帳の結果が見つかりません（[割り勘帳 v1 …] の行が無い）。" + AGAIN)
    if len(heads) > 1:
        raise Problem("結果が2つ以上入っています。使うほうを1つだけにしてください。")
    book_id = HEAD.fullmatch(lines[heads[0]]).group(1)
    if book_id not in (book["id"], book.get("first_id")):
        raise Problem(f"別の帳の結果です（結果は {book_id}、この帳は {book['id']}）。画面を作ったときの帳を使ってください。帳を直すときは、画面を作ったときの帳とこの結果から write で新しい帳を作り、そちらを直して、画面を作り直します。")
    body = lines[heads[0] + 1:]
    end = next((i for i, x in enumerate(body) if TAIL.fullmatch(x)), None)
    if end is None:
        raise Problem("結果が途中で切れています（[おわり …] の行が無い）。" + AGAIN)
    size, crc = TAIL.fullmatch(body[end]).groups()
    body = body[:end]
    if len(body) != int(size) or f"{zlib.crc32(chr(10).join([book_id] + body).encode()):08x}" != crc:
        raise Problem("結果の一部が抜けているか、書き換わっています。貼られた文と、保存した文が同じか確かめてください。同じなら、" + AGAIN)

    fams = [g["id"] for g in book["families"]]
    items, people = {x["id"]: dict(x) for x in book["items"]}, {x["id"]: dict(x) for x in book["people"]}
    groups = {g["id"]: g["name"] for g in book["families"]}
    heads, payers = {}, {}  # heads：伝票の最初の品のid → 伝票。payers：画面で決めた、伝票ごとの会計した組
    for it in book["items"]:
        if it["shop"] not in heads.values():
            heads[it["id"]] = it["shop"]
    notes, rows, told = [], {}, None
    for line in body:
        kind, _, rest = line.partition(" ")
        if kind in ("品", "合計"):
            raise Problem("結果の中で品目や合計が変わっています。品目は画面では直せません。帳を直して、画面を作り直してください。")
        if kind == "組":
            try:
                x = json.loads(rest)
                assert x["id"] in groups
            except (ValueError, KeyError, TypeError, AssertionError):
                raise Problem(f"結果の中に読めない行があります：{hide(line)}")
            name = text(x.get("name"), "組の名前")
            notes.append(f"組「{groups[x['id']]}」を「{name}」に変更")
            groups[x["id"]] = name
        elif kind == "会計":
            first, _, g = rest.partition(" ")
            if first not in heads or g not in groups:
                raise Problem(f"この帳に無いidがあります：{rest}")
            payers[heads[first]] = g
        elif kind == "人":
            try:
                x = json.loads(rest)
                assert re.fullmatch(r"[A-Za-z0-9]+", x["id"]) and x["id"] not in fams
            except (ValueError, KeyError, TypeError, AssertionError):
                raise Problem(f"結果の中に読めない行があります：{hide(line)}")
            if x.get("fam") not in fams + ["*"]:
                raise Problem(f"「{hide(x.get('name'))}」の組が、この帳にありません。")
            name, before = text(x.get("name"), "人の名前"), people.get(x["id"])
            place = {**groups, "*": "全部の組"}
            if not before:
                notes.append(f"人「{name}」を追加（組は「{place[x['fam']]}」）")
            else:
                if before["name"] != name:
                    notes.append(f"人「{before['name']}」を「{name}」に変更")
                if before["fam"] != x["fam"]:
                    notes.append(f"人「{name}」の組を、「{place[before['fam']]}」から「{place[x['fam']]}」に変更")
            people[x["id"]] = {"id": x["id"], "name": name, "fam": x["fam"]}
        elif kind == "削除":
            gone = people.pop(rest, None)
            if not gone:
                raise Problem(f"この帳に無いidがあります：{rest}")
            notes.append(f"人「{gone['name']}」を削除")
        elif kind == "負担":
            told = rest.split()
        elif re.fullmatch(r"[A-Za-z0-9]+", kind):
            rows[kind] = rest.split()
        else:
            raise Problem(f"結果の中に読めない行があります：{hide(line)}")
    families = [{**g, "name": groups[g["id"]]} for g in book["families"]]
    try:
        check_names(families, people.values())
    except Problem as e:
        raise Problem(f"{e}画面の「名前を編集」で直して、もう一度コピーしてもらってください。")
    for shop, g in payers.items():
        mine = [it for it in items.values() if it["shop"] == shop]
        was = list(dict.fromkeys(groups[it["payer"]] for it in mine))
        notes.append(f"{shop}の会計を、「{'」と「'.join(was)}」から「{groups[g]}」に変更")
        for it in mine:
            it["payer"] = g
    strange = [i for i in rows if i not in items] + sorted({w for r in rows.values() for u in r if u != "-" for w in u.split("+")} - set(people) - set(fams))
    if strange:
        raise Problem(f"この帳に無いidがあります：{'、'.join(strange)}")
    missing = [it["name"] for i, it in items.items() if len(rows.get(i, [])) != it["qty"]]
    if missing:
        raise Problem(f"個数の合わない品があります：{'、'.join(missing)}。" + AGAIN)

    now = {**book, "families": families, "items": list(items.values()), "people": list(people.values()), "notes": notes, "payers": payers}
    if money:
        check_paid(now)
    picks = {f"{i}_{n}": u.split("+") for i, r in rows.items() for n, u in enumerate(r, 1) if u != "-"}
    if any(set(picks.get(f"{i}_1", [])) != set(fams) for i, it in items.items() if it.get("flat")):
        raise Problem("均等に引く割引の行が変わっています。" + AGAIN)
    if money and told and told != [str(x) for x in compute(now, picks)["owe"]]:
        raise Problem("画面の計算と、この道具の計算が合いません。ページは作っていません。")
    return now, picks


# ---- 画面の状態を、帳に書き込む ----
def every(book):
    return {g["id"] for g in book["families"]}


def units_of(book, picks, it):
    """1個ずつの、食べた人のidの一覧（まだなら空）"""
    return [picks.get(f"{it['id']}_{n}", []) for n in range(1, it["qty"] + 1)]


def seen(book, picks):
    """画面の状態を、idを使わずに表した形。書き込む前と後を比べるため"""
    name = {x["id"]: (x["id"] in every(book), key(x["name"])) for x in book["families"] + book["people"]}
    return ([name[g["id"]] for g in book["families"]], {name[p["id"]]: name.get(p["fam"]) for p in book["people"]},
            [(name[it["payer"]], [{name[i] for i in u} for u in units_of(book, picks, it)]) for it in book["items"]])


def written(raw, book, now, picks):
    """画面の状態（会計・名前・人・食べた人）を全部書き込んだ帳と、空ける所の一覧 [(どこ, 項目, 入れる値)] を返す。
    空ける所：前の版の帳で決まっておらず、画面でも選び直していない所。今なら聞くので、埋めたままにしない。
    no は行の目印で、あとで直した所を見せるのに使う"""
    name = {x["id"]: x["name"] for x in now["families"] + now["people"]}
    renamed = {key(g["name"]): name[g["id"]] for g in book["families"]}
    persons = {key(p["name"]) for p in now["people"]}
    member = lambda fam: [p["name"] for p in now["people"] if p["fam"] == fam]
    who = lambda i: {"group": name[i]} if i in every(book) and key(name[i]) in persons else name[i]
    unit = lambda ids: [EVERY] if set(ids) == every(book) else [who(i) for i in ids]
    out = {"written": secrets.token_hex(4), "title": raw["title"], "date": raw.get("date"), "groups": [{"name": g["name"], "people": member(g["id"])} for g in now["families"]],
           "shared_people": member("*"), "slips": []}
    listed_ = [(g, "people", x.get("people")) for g, x in zip(out["groups"], raw["groups"])] + [(out, "shared_people", raw.get("shared_people"))]
    blanks = [(d, k, v) for d, k, v in listed_ if v and not isinstance(v, list)]
    rows, no = iter(now["items"]), 0
    for n, (slip, label) in enumerate(zip(raw["slips"], book["paid"]), 1):
        kinds = {k: [(x, next(rows)) for x in slip.get(k) or []] for k in ("items", "even_discounts")}
        payers = {it["payer"] for pairs in kinds.values() for _, it in pairs}
        unsure = set() if label in now["payers"] else book["unsure"] & ({label} | {it["id"] for pairs in kinds.values() for _, it in pairs})
        base = name[next(iter(payers))] if len(payers) == 1 else renamed[key(slip["payer"])] if slip.get("payer") else None
        new = {"no": n, "shop": slip["shop"], **({"payer": base} if base else {}), "paid": slip["paid"], **({"extras": slip["extras"]} if slip.get("extras") else {})}
        if label in unsure:
            blanks.append((new, "payer", ""))
        for k, pairs in kinds.items():
            new[k] = []
            for x, it in pairs:
                no += 1
                row = {"no": no, **{a: b for a, b in x.items() if a not in ("no", "payer", "eaten")}}
                if len(payers) > 1 or unsure:  # 会計した組が品ごとに違う伝票では、どの行にも書く
                    row["payer"] = name[it["payer"]]
                if it["id"] in unsure:
                    blanks.append((row, "payer", ""))
                if k == "items":
                    row.update(qty=it["qty"], eaten=[unit(u) for u in units_of(now, picks, it)])
                new[k].append(row)
        for k in ("items", "even_discounts"):
            if not new[k]:
                del new[k]
        out["slips"].append(new)
    again = build(out, old=True)
    if seen(again, again["picks"]) != seen(now, picks):
        raise Problem("画面の状態を、帳に正しく書き込めませんでした。帳は作っていません。")
    return out, blanks


def pretty(v, pad=""):
    """直しやすい形のJSON。短い { } や [ ] は1行にする"""
    line = json.dumps(v, ensure_ascii=False)
    if not isinstance(v, (dict, list)) or (len(line) <= 160 and pad):
        return line
    rows = [json.dumps(k, ensure_ascii=False) + ": " + pretty(x, pad + "  ") for k, x in v.items()] if isinstance(v, dict) else [pretty(x, pad + "  ") for x in v]
    return ("{" if isinstance(v, dict) else "[") + ",".join(f"\n{pad}  {x}" for x in rows) + f"\n{pad}" + ("}" if isinstance(v, dict) else "]")


def changes(a, b, blanks=()):
    """書き込んだ帳 a と、それを直した帳 b の違い。行は目印（no）で対にし、中身どうしを比べる（文にするのは、違うと分かった後）。
    blanks：a で空けた所の、伝票か行の目印"""
    out = []
    title = lambda c: (("題名", c["title"]), ("日付", c["date"]))
    out += [f"{what}：{x} → {y}" for (what, x), (_, y) in zip(title(a), title(b)) if x != y]
    # 名簿の同じ場所の名前が書き換わっていたら、改名として見せる。組と人は分ける
    call = {}  # a のid → 今の名前
    for kind, what in (("families", "組の名前"), ("people", "人の名前")):
        olds, news = [x["name"] for x in a[kind]], [x["name"] for x in b[kind]]
        names = {x: y for x, y in zip(olds, news) if x not in news and y not in olds} if len(olds) == len(news) else {}
        out += [f"{what}：「{x}」 → 「{y}」" for x, y in names.items()]
        call.update({x["id"]: names.get(x["name"], x["name"]) for x in a[kind]})
    na, nb = call, {x["id"]: x["name"] for x in b["families"] + b["people"]}
    ga, gb = ([n[g["id"]] for g in c["families"]] for c, n in ((a, na), (b, nb)))
    pa, pb = ({n[p["id"]]: n.get(p["fam"], "全部の組") for p in c["people"]} for c, n in ((a, na), (b, nb)))
    out += [f"組「{g}」：消しました" for g in ga if g not in gb] + [f"組「{g}」：足しました" for g in gb if g not in ga]
    out += [f"人「{p}」：消しました" for p in pa if p not in pb] + [f"人「{p}」：足しました（組は「{pb[p]}」）" for p in pb if p not in pa]
    out += [f"人「{p}」の組：{pa[p]} → {pb[p]}" for p in pa if p in pb and pa[p] != pb[p]]
    kept = lambda xs, ys: [x for x in xs if x in ys]
    moved = lambda what, xs, ys: [f"{what}の並び順を変えました"] if kept(xs, ys) != kept(ys, xs) else []
    out += moved("組", ga, gb) + ["人の並び順を変えました"] * any(moved("", *([p for p in n if pa.get(p) == pb.get(p) == g] for n in (pa, pb))) for g in [*ga, "全部の組"])

    def unit(c, n, ids):
        """1個を食べた人。まだ・全員・組・人を、名前とは別の印で分ける"""
        return EVERY if set(ids) == every(c) else tuple(sorted((i in every(c), n[i]) for i in ids))

    def said(u):
        return u if u == EVERY else "".join(f"{'組' if home else ''}「{x}」" for home, x in u) + (f"の{len(u)}人" if len(u) > 1 and not any(home for home, _ in u) else "") or "まだ"

    def rows(c, n):
        slip, found = {s["label"]: s for s in c["slips"]}, {}
        for it in c["items"]:
            twins = [x["id"] for x in c["items"] if x["shop"] == it["shop"] and key(x["name"]) == key(it["name"])]
            where, mark = f"{it['shop']}「{it['name']}」" + (f"（{twins.index(it['id']) + 1}行目）" if len(twins) > 1 else ""), c["marks"][it["id"]]
            found[repr(mark) if mark is not None else it["id"]] = {"where": where, "slip": slip[it["shop"]], "payer": n[it["payer"]], "eaten": [unit(c, n, u) for u in units_of(c, c["picks"], it)],
                                                                   **{k: it[k] for k in ("name", "price", "qty", "rate")}, "flat": it.get("flat"), "amounts": it.get("amounts")}
        return found

    ra, rb, sa, sb = rows(a, na), rows(b, nb), {repr(s["no"]): s for s in a["slips"]}, {repr(s["no"]): s for s in b["slips"] if s["no"] is not None}
    lost = [k for new, old in ((rb, ra), (sb, sa)) for k in new if k not in old and not k.startswith("i")]
    if lost:
        raise Problem(f"前の帳に無い目印（no）があります：{'、'.join(lost)}。足した行や伝票には、no を書かないでください。")
    for no, kind in blanks:
        (ra if kind == "行" else sa)[repr(no)]["payer"] = "（確かめていない）"
    touched = set()  # 値段・税・割引のどれかを直した伝票（今の目印）
    group = lambda c, n, s: next((n[g["id"]] for g in c["families"] if key(g["name"]) == key(s["payer"])), s["payer"]) if s["payer"] else "なし"
    bases = {}
    for s in b["slips"]:
        o, label = sa.get(repr(s["no"])), s["label"]
        if not o:
            out.append(f"足した伝票：{label}（支払額 {yen(b['paid'][label])}）")
            touched.add(label)
            continue
        if o["shop"] != s["shop"]:
            out.append(f"店の名前：「{o['shop']}」 → 「{s['shop']}」")
        if a["paid"][o["label"]] != b["paid"][label]:
            out.append(f"{label}の支払額：{yen(a['paid'][o['label']])} → {yen(b['paid'][label])}")
        if a["extras"][o["label"]] != b["extras"][label]:
            kind = lambda x: "・".join(([f"税率{x['rate']}%"] if x["rate"] else []) + (["税" if x["tax"] else "税でない"] if "tax" in x else []) + ([f"税の{'前' if x['before_tax'] else '後'}"] if "before_tax" in x else []))
            show = lambda rows_: "、".join(f"「{x['name']}」{yen(x['amount'])}" + (f"（{kind(x)}）" if kind(x) else "") for x in rows_) or "なし"
            out.append(f"{label}の税・割引など：{show(a['extras'][o['label']])} → {show(b['extras'][label])}")
            if [(x["amount"], x["rate"]) for x in a["extras"][o["label"]]] != [(x["amount"], x["rate"]) for x in b["extras"][label]]:
                touched.add(label)
        bases[label] = (group(a, na, o), group(b, nb, s))
    out += [f"消した伝票：{s['label']}" for k, s in sa.items() if k not in sb] + moved("伝票", *([repr(s["no"]) for s in c["slips"]] for c in (a, b)))
    whole_slip = {}  # 伝票の全部の行の会計が同じように変わったら、1行で見せる
    for k, y in rb.items():
        whole_slip.setdefault(y["slip"]["label"], set()).add((ra[k]["payer"], y["payer"]) if k in ra else None)
    whole_slip = {k: next(iter(v)) for k, v in whole_slip.items() if len(v) == 1 and None not in v}
    out += [f"{k}の会計：{x} → {y}" for k, (x, y) in whole_slip.items() if x != y]
    paid_moves = {y["slip"]["label"] for k, y in rb.items() if k in ra and ra[k]["payer"] != y["payer"]}
    out += [f"{k}の伝票の payer：{x} → {y}（品ごとの会計は変わりません）" for k, (x, y) in bases.items() if x != y and k not in paid_moves]
    people = lambda e: said(e[0]) if len(e) == 1 else "、".join(f"{n}個目 {said(u)}" for n, u in enumerate(e, 1))
    each = lambda y, n: f" {n}個目" if y["qty"] > 1 else ""
    full = lambda x: f"{x['where']} {yen(x['price'])}" + ("" if x["flat"] else f" ×{x['qty']}（食べた人：{people(x['eaten'])}）")
    for k, x in ra.items():
        if k not in rb:
            out.append(f"消した品：{full(x)}")
            touched |= {s["label"] for s in b["slips"] if repr(s["no"]) == repr(x["slip"]["no"])}
    for k, y in rb.items():
        x, w = ra.get(k), y["where"]
        if not x:
            out.append(f"足した品：{full(y)}、会計 {y['payer']}")
            touched.add(y["slip"]["label"])
            continue
        if x["name"] != y["name"]:
            out.append(f"{x['where']}の名前：「{y['name']}」に変更")
        if x["slip"]["no"] != y["slip"]["no"]:
            out.append(f"{w}：{x['slip']['label']} の伝票から移動")
            touched |= {y["slip"]["label"]} | {s["label"] for s in b["slips"] if repr(s["no"]) == repr(x["slip"]["no"])}
        switched = x["flat"] != y["flat"]
        if switched:
            kind = lambda z: "全部の組で均等に引く割引" if z["flat"] else f"ふつうの品（食べた人：{people(z['eaten'])}）"
            out.append(f"{w}：{kind(x)} → {kind(y)}")
            touched.add(y["slip"]["label"])
        for what, p, q in ((f"の{'額' if y['flat'] else '単価'}", yen(x["price"]), yen(y["price"])), ("の個数", x["qty"], y["qty"]), ("の税率", x["rate"] or "なし", y["rate"] or "なし"))[: 2 if switched else 3]:
            if p != q:
                out.append(f"{w}{what}：{p} → {q}")
                touched.add(y["slip"]["label"])
        if x["payer"] != y["payer"] and y["slip"]["label"] not in whole_slip:
            out.append(f"{w}の会計：{x['payer']} → {y['payer']}")
        if switched:
            continue
        if len(x["eaten"]) != len(y["eaten"]):
            out.append(f"{w}の食べた人：（前）{people(x['eaten'])} →（今）{people(y['eaten'])}")
        elif not y["flat"]:
            out += [f"{w}{each(y, n)}の食べた人：{said(p)} → {said(q)}" for n, (p, q) in enumerate(zip(x["eaten"], y["eaten"]), 1) if p != q]
    # 税や割引を入れた額：並べ替えだけで動いたら、品と額を出す。値段などを直した伝票では、ほかの品の額が動いたことだけを知らせる
    others = {}
    for k, y in rb.items():
        x = ra.get(k)
        if not x or x["amounts"] is None or x["flat"] or y["flat"]:
            continue
        label, shifts = y["slip"]["label"], [(n, p, q) for n, (p, q) in enumerate(zip(x["amounts"], y["amounts"]), 1) if p != q]
        if label not in touched:
            out += [f"{y['where']}{each(y, n)}の、税や割引を入れた額：{yen(p)} → {yen(q)}（品の並び順が変わり、端数の1円が移りました）" for n, p, q in shifts]
        elif (x["price"], x["qty"], x["rate"]) == (y["price"], y["qty"], y["rate"]):
            others[label] = others.get(label, 0) + len(shifts)
    out += [f"{label}：直していない品{n}個も、税や割引を割り振り直して、額が変わりました" for label, n in others.items() if n]
    out += [x for s in b["slips"] if repr(s["no"]) in sa for x in moved(f"{s['label']}の品", *([k for k, r in c.items() if repr(r["slip"]["no"]) == repr(s["no"]) and not (k in ra and k in rb and ra[k]["flat"] != rb[k]["flat"])] for c in (ra, rb)))]
    return out


def pay_text(book):
    """いまの帳のとおりに精算したら、だれがだれにいくらか"""
    c, name = compute(book, book["picks"]), [g["name"] for g in book["families"]]
    if c["left"]:
        return f"まだの品があと{len(c['left'])}個あるので、決まっていません"
    name = [hide(x) for x in name]  # 画面で直す前の名前には、番号が残っていることがある
    return "、".join(f"{name[x]} → {name[y]} {yen(n)}" for x, y, n in c["pay"]) or "お金のやりとりはありません"


def resume_of(book, families, people, payers, picks):
    """続きの画面に渡す中身。組の名前と会計は、直したときだけ入れる"""
    out = {"people": people, "picks": picks}
    if families != book["families"]:
        out["families"] = families
    if payers:
        out["payers"] = payers
    return out


# ---- ページを作る ----
def fill(name, values):
    """ひな型の {{名前}} を1度だけ置き換える（中身に {{…}} があっても触らない）"""
    return re.sub(r"\{\{([A-Z]+)\}\}", lambda m: values[m.group(1)], (ASSETS / name).read_text(encoding="utf-8"))


def tap_page(book, resume):
    keys = ("id", "title", "date", "families", "people", "items", "extras", "paid", "picks")
    data = {k: book[k] for k in keys}
    data["items"] = [{k: v for k, v in it.items() if k != "amounts"} for it in book["items"]]
    if book.get("first_id", book["id"]) != book["id"]:
        data["first"] = book["first_id"]
    if resume:
        data["resume"] = resume
    data["rules"] = {"unseen": UNSEEN, "dash": DASH, "gap": GAP, "day": DAY, "secret": SECRET, "words": WORDS}
    rules = json.dumps(data.pop("rules"), separators=(",", ":"))  # 見えない文字を含むので、ASCIIだけで書く
    blob = json.dumps(data, ensure_ascii=False, separators=(",", ":"))[:-1] + f',"rules":{rules}}}'
    for c in "<>&\u2028\u2029":  # </script> などで途中で終わらないようにする
        blob = blob.replace(c, f"\\u{ord(c):04x}")
    return fill("tap.html", {"TITLE": html.escape(book["title"]), "BOOK": blob})


def split_terms(rows):
    """内訳の1円未満をそろえる。rows は組ごとの (ほかの組と分けた分, 全部の組で割る分, 2つを足した円)。前の2つは1円を60等分した整数。
    どの値も切り捨てか切り上げにして、横（組の負担）と縦（品の合計）の両方を合わせる。端数の無い値は動かさない"""
    out, free = [], []
    up = sum(r[0] for r in rows) // PARTS - sum(r[0] // PARTS for r in rows)  # 「分けた分」の列で、切り上げる組の数
    for n, (some, every, yen_) in enumerate(rows):
        more = yen_ - some // PARTS - every // PARTS  # この組で切り上げる数（0〜2）
        a = 1 if more == 2 or (more == 1 and not every % PARTS) else 0
        if more == 1 and some % PARTS and every % PARTS:
            free.append(n)
        up -= a
        out.append([some // PARTS + a, every // PARTS + more - a])
    for n in sorted(free, key=lambda n: (-(rows[n][0] % PARTS), n))[:max(up, 0)]:
        out[n][0] += 1
        out[n][1] -= 1
    return out


def seisan_page(book, picks, c):
    e = html.escape
    fams = book["families"]
    ids, names = [g["id"] for g in fams], {x["id"]: x["name"] for x in fams + book["people"]}
    color = {g: f"c{n}" for n, g in enumerate(ids)}
    fam_of = {p["id"]: p["fam"] for p in book["people"]}
    size = len(ids)

    def belong(i):
        """お店ごとの札の名前。5組からは色がくり返すので、組の名前を添える"""
        fam = fam_of.get(i)
        return names[i] + (f"（{names[fam]}）" if size > 4 and fam in ids and key(names[fam]) != key(names[i]) else "")

    def tag(name, group=None):
        """組や人の札。group は色を付ける組。無ければ枠線だけ"""
        return f'<span class="tag {color[group] if group else "all"}">{e(name)}</span>'

    def label(pick):
        return "、".join(names[i] for i in pick)

    def line(name, right, n=1):
        return f"<li><span>{e(name)}{f' ×{n}' if n > 1 else ''}</span><b>{e(right)}</b></li>"

    def grouped(units, key):
        out = {}
        for u in units:
            out.setdefault(key(u), []).append(u)
        return out.items()

    units = []
    for it in book["items"]:
        for n, amount in enumerate(it["amounts"], 1):
            pick = picks[f"{it['id']}_{n}"]
            units.append({"it": it, "amount": amount, "pick": pick, "pay": payers_of(book, pick)})

    def by_pick(u):
        return u["it"]["id"], tuple(u["pick"])

    def by_shop(rows, tail=lambda u: "", right=None):
        """店の小見出しと、同じ品をまとめた一覧"""
        out = ""
        for shop, us in grouped(rows, lambda u: u["it"]["shop"]):
            out += f"<h4>{e(shop)}</h4><ul>"
            for _, same in grouped(us, by_pick):
                total = sum(u["amount"] for u in same)
                out += line(same[0]["it"]["name"] + tail(same[0]), right(total, same[0]) if right else yen(total), len(same))
            out += "</ul>"
        return out

    def divided(total, u):
        return f"{yen(total)} ÷ {len(u['pay'])}"

    whole_ = [u for u in units if len(u["pay"]) == size]
    everyone = f"{size}組で割る"

    def of_whom(u):
        return "" if u["pick"] == ids else f"（{label(u['pick'])}）"

    hito = ""
    if whole_:
        total = sum(u["amount"] for u in whole_)
        rows = "".join(line(same[0]["it"]["name"] + of_whom(same[0]), yen(sum(u["amount"] for u in same)), len(same)) for _, same in grouped(whole_, by_pick))
        each = yen(total // size) if total % size == 0 else f"1円未満{'の値引き' if total < 0 else ''}" if abs(total) < size else f"約{yen((total * 2 + size) // (size * 2))}"
        hito += f'<section class="band" style="padding-top:0"><div class="in"><h2><span>{everyone}</span><b>{yen(total)}</b></h2><ul class="com">{rows}{line("1組あたり", each)}</ul></div></section>'
    owns = [sum(u["amount"] for u in units if u["pay"] == [g]) for g in ids]
    terms_of = split_terms([(sum(u["amount"] * PARTS // len(u["pay"]) for u in units if 1 < len(u["pay"]) < size and g in u["pay"]), sum(u["amount"] for u in whole_) * PARTS // size, c["owe"][n] - owns[n]) for n, g in enumerate(ids)])
    for n, g in enumerate(ids):
        own = [u for u in units if u["pay"] == [g]]
        some = [u for u in units if 1 < len(u["pay"]) < size and g in u["pay"]]
        own_sum, (some_sum, whole_sum) = owns[n], terms_of[n]
        terms = [t for t in ((f"食べた分 {yen(own_sum)}", own), (f"ほかの組と分けた分 {yen(some_sum)}", some), (f"{size}組で割る分 {yen(whole_sum)}", whole_)) if t[1]]
        eq = " ".join(f"<span>{'＋ ' if i else ''}{money(t[0])}</span>" for i, t in enumerate(terms)) or "この組が食べた品はありません"
        cards = ""
        for p in book["people"]:
            mine = [u for u in own if u["pick"] == [p["id"]]]
            if p["fam"] == g and mine:
                cards += f'<article><h3><span>{e(p["name"])}</span><b>{yen(sum(u["amount"] for u in mine))}</b></h3>{by_shop(mine)}</article>'
        both = [u for u in own if len(u["pick"]) > 1 or u["pick"][0] in ids]
        if both:
            cards += f'<article><h3><span>{e(names[g])}の分</span><b>{yen(sum(u["amount"] for u in both))}</b></h3>{by_shop(both, lambda u: "" if u["pick"] == [g] else of_whom(u))}</article>'
        if some:
            cards += f'<article><h3><span>ほかの組と分けた分</span><b>{yen(some_sum)}</b></h3>{by_shop(some, of_whom, divided)}</article>'
        hito += f'<section class="band fam {color[g]}"><div class="in"><h2><span>{e(names[g])}の内訳</span><b>{yen(c["owe"][n])}</b></h2><p class="eq">{eq}</p><div class="ps">{cards}</div></div></section>'

    mise = ""
    for shop, us in grouped(units, lambda u: u["it"]["shop"]):
        rows, mixed = "", len({u["it"]["payer"] for u in us}) > 1
        for _, same in grouped(us, lambda u: u["it"]["id"]):
            it, chips = same[0]["it"], []
            for _, alike in grouped(same, by_pick):
                u = alike[0]
                named = u["pick"] != ids and all(fam_of.get(x, x) in ids for x in u["pick"])  # 組の決まった人や組だけ
                if len(u["pay"]) == size and not named:
                    chip = ((everyone if u["pick"] == ids else label(u["pick"]), None),)
                elif len(u["pay"]) == 1:
                    who = label(u["pick"]) if len(u["pick"]) > 1 else belong(u["pick"][0])
                    chip = ((who + (f"（{names[u['pay'][0]]}）" if size > 4 and len(u["pick"]) > 1 else ""), u["pay"][0]),)
                else:  # 何組かで分けた1個は、名前ごとに札を分ける
                    chip = tuple((belong(i), fam_of.get(i, i)) for i in u["pick"])
                chips.append((chip, len(alike)))
            tags = ""
            for chip, m in chips:
                times = f" ×{m}" if m > 1 else ""
                if len(chip) == 1:
                    tags += tag(chip[0][0] + times, chip[0][1])
                else:  # 何個かある品では、どの札で1個を分けたか分かるように添える
                    tail = f"<small>で1個を分けた{times}</small>" if it["qty"] > 1 else ""
                    tags += f'<span class="shared">{"".join(tag(*k) for k in chip)}{tail}</span>'
            each = [u["amount"] for u in same]
            small = f'<small>{"、<br>".join(f"{money(yen(a))} ×{each.count(a)}" for a in sorted(set(each), reverse=True))}</small>' if it["qty"] > 1 else ""
            who = f'<small class="by">会計は{e(names[it["payer"]])}</small>' if mixed else ""
            rows += f'<li><div><span>{e(it["name"])}{who}</span><b>{yen(sum(u["amount"] for u in same))}</b></div><div><p>{tags}</p>{small}</div></li>'
        extra = book["extras"].get(shop)
        note = f'<p class="note">{money(e("、".join(x["name"] + " " + yen(x["amount"]) for x in extra)))}は、値段の割合で各品の額に入れてあります。</p>' if extra else ""
        mise += f'<section class="band shop"><div class="in"><h2><span>{e(shop)}</span><b>{yen(sum(u["amount"] for u in us))}</b></h2><ul>{rows}</ul>{note}</div></section>'

    y, m, d = map(int, book["date"].split("-"))
    pay = "".join(f'<li><p>{tag(names[ids[a]], ids[a])}<span>→</span>{tag(names[ids[b]], ids[b])}</p><b>{yen(x)}</b></li>' for a, b, x in c["pay"]) or "<li>お金のやりとりはありません</li>"
    ratio = "".join(f'<i class="{color[g]}" style="flex:{max(c["owe"][n], 0)} 1 0"></i>' for n, g in enumerate(ids))
    total = "".join(f'<div class="{color[g]}"><span>{e(names[g])}</span><b>{yen(c["owe"][n])}</b></div>' for n, g in enumerate(ids))
    shops = ""
    for shop, items in grouped(book["items"], lambda it: it["shop"]):
        paid = {g: sum(sum(it["amounts"]) for it in items if it["payer"] == g) for g in ids if any(it["payer"] == g for it in items)}
        who = "、".join(names[g] + (f" {yen(v)}" if len(paid) > 1 else "") for g, v in paid.items())
        shops += f'<li><span>{e(shop)}</span><p><small>{money(e(who))}が会計</small><b>{yen(sum(paid.values()))}</b></p></li>'
    kinds = list(dict.fromkeys("割引" if x["amount"] < 0 else "税" if x.get("tax", "税" in x["name"]) else x["name"] for rows in book["extras"].values() for x in rows))
    kinds.sort(key=lambda k: {"税": 0, "割引": 1}.get(k, 2))
    note = f'<p class="note">各品の額は、{e("と".join(kinds))}を入れたあとの額です。</p>' if kinds else ""
    legend = "".join(tag(names[g], g) for g in ids) + (tag(everyone) if any(u["pick"] == ids for u in units) else "")  # 下の一覧に出る札だけ
    return fill("seisan.html", {"TITLE": e(book["title"]), "DATE": f"{y}年{m}月{d}日", "PAY": pay, "TOTAL": yen(c["total"]), "RATIO": ratio, "SUM": total,
                                "SHOPS": shops, "NOTE": note, "HITO": hito, "KEY": legend, "MISE": mise})


# ---- 入口 ----
NOWRAP = re.compile(r"-?\d[\d,]*円")


def money(escaped):
    """金額の途中で折り返さないように包む（エスケープ済みの文に使う）"""
    return NOWRAP.sub(lambda m: f'<span class="yen">{m.group()}</span>', escaped)


def save(path, content, kind=".html"):
    path = Path(path)
    if path.suffix.lower() != kind:
        raise Problem(f"書き出す先は {kind} にしてください。")
    if kind == ".json" and path.exists():
        raise Problem(f"同じ名前の帳が、もうあります：{path}。上書きしません。帳-03.json のように、次の番号にしてください。")
    path.write_text(content, encoding="utf-8")
    print(f"作りました：{path}")


def write(book, result):
    """帳と結果のファイルから、(画面の状態を書き込んだ帳, 画面の状態, 空ける所) を作る"""
    try:
        raw = read_book(book)
    except Problem as e:
        raise Problem(f"{e}同じ項目が2回あるときは、使う人に聞いてから、元の帳のあとに書いたほうだけを残し（画面はそちらで作られています）、もう一度 write してください。違うほうが正しければ、できた帳で直します。" if "2回あります" in str(e) else str(e))
    old = build(raw, old=True)
    now, picks = read_result(old, read_file(result, "結果のファイル"), money=False)
    new, blanks = written(raw, old, now, picks)
    return new, now, blanks


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="割り勘帳の道具")
    sub = ap.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="品目の合計と支払額を確かめる")
    check.add_argument("book")
    check.add_argument("--before", nargs=2, metavar=("帳", "結果"), help="write に渡した帳と結果。そこから直した所を見せる")
    tap = sub.add_parser("tap", help="食べた人をタップする画面を作る")
    tap.add_argument("book")
    tap.add_argument("-o", "--out", required=True)
    tap.add_argument("--resume", help="同じ帳の、途中の結果。続きから選べる画面にする")
    for name, note in (("seisan", "結果から精算ページを作る"), ("write", "画面の状態を全部書き込んだ、新しい帳を作る")):
        x = sub.add_parser(name, help=note)
        x.add_argument("book")
        x.add_argument("result")
        x.add_argument("-o", "--out", required=True)
    a = ap.parse_args()

    if a.command == "write":
        new, now, blanks = write(a.book, a.result)
        for d, k, v in blanks:
            d[k] = v
        for x in now["notes"]:
            print(f"画面での変更：{hide(x)}")
        save(a.out, pretty(new) + "\n", ".json")
        print("画面の会計・名前・人・食べた人を、全部書き込みました。この帳の、違っている所だけを直してください。")
        if blanks:
            print(f"前の帳で決まっていなかった所が{len(blanks)}か所あり、空けてあります。check が聞く所を、使う人に確かめて書いてください。")
        return
    book = build(read_book(a.book))
    price_units(book["items"], book["extras"])
    check_paid(book)
    for it in book["items"]:
        if a.command != "seisan" and it["price"] < 0 and not it.get("flat") and any(x["amount"] > 0 for x in book["extras"][it["shop"]]):
            print(f"{it['shop']}「{it['name']}」は、税の前の値引きとして計算します。税の後に全部の組で均等に引く割引なら、even_discounts に書き直してください。税の前の割引をみんなで均等に引くなら、このままで、食べた人（eaten）を全員にします。")
    if a.command == "tap" and not a.resume:
        return save(a.out, tap_page(book, None))
    if a.command != "check":
        now, picks = read_result(book, read_file(a.result if a.command == "seisan" else a.resume, "結果のファイル"))
        for x in now["notes"]:
            print(f"画面での変更：{hide(x)}")
    if a.command == "tap":
        head = {it["shop"]: it["id"] for it in reversed(book["items"])}
        return save(a.out, tap_page(book, resume_of(book, now["families"], now["people"], {head[s]: g for s, g in now["payers"].items()}, picks)))
    if a.command == "check":
        for shop, total in slip_sums(book["items"]).items():
            print(f"{shop}：品目の合計 {yen(total)} ＝ 支払額")
        table = tax_rows(book)
        if table:
            print("税率ごとの対象額と税（レシートの「8%対象」「10%対象」の額と見くらべてください）：\n" + tax_table(table))
            for shop in dict.fromkeys(t[0] for t in table):
                for x in book["extras"][shop]:
                    if not x.get("tax"):
                        print(f"　{shop}「{x['name']}」{yen(x['amount'])}：{'税率' + x['rate'] + '%の品だけ' if x['rate'] else '全部の品'}にかかる（税の{'前' if x.get('before_tax') else '後'}）")
        goods = [x for x in book["items"] if not x.get("flat")]
        print(f"合計 {yen(book['expected'])}、{len(goods)}品目・{sum(x['qty'] for x in goods)}個")
        if a.before:
            new, _, blanks = write(*a.before)
            old = build(new, old=True)
            try:
                price_units(old["items"], old["extras"])
                before = pay_text(old)
            except Problem:
                before = "前の帳の金額が合わないので、出せません"
                for it in old["items"]:
                    it.pop("amounts", None)
            print("直した所：")
            for x in changes(old, book, [(d["no"], "伝票" if "shop" in d else "行") for d, k, _ in blanks if k == "payer"]) or ["ありません"]:
                print(f"・{hide(x)}")
            print(f"だれがだれにいくら：\n　前　{before}\n　今　{pay_text(book)}")
        return
    c = compute(now, picks)
    if c["left"]:
        rows = "\n".join(f"・{it['shop']} {it['name']}{f' {n}個目' if it['qty'] > 1 else ''}" for it, n in c["left"])
        raise Problem(f"食べた人がまだの品が、あと{len(c['left'])}個あります。精算ページは作っていません。\n{rows}")
    if sum(c["owe"]) != book["expected"] or c["total"] != book["expected"]:
        raise Problem("検算が合いません。精算ページは作っていません。")
    for g, owe, paid in zip(now["families"], c["owe"], c["paid"]):
        print(f"{g['name']}：負担 {yen(owe)}、会計で払った額 {yen(paid)}")
    for frm, to, amount in c["pay"]:
        print(f"{now['families'][frm]['name']} → {now['families'][to]['name']} {yen(amount)}")
    if not c["pay"]:
        print("お金のやりとりはありません")
    print(f"負担の合計 {yen(sum(c['owe']))} ＝ 支払総額")
    save(a.out, seisan_page(now, picks, c))


if __name__ == "__main__":
    try:
        main()
    except Problem as e:
        print(f"確かめてください：{e}", file=sys.stderr)
        sys.exit(1)
