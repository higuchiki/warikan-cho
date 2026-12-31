#!/usr/bin/env python3
"""割り勘帳の道具。Python 3.8以上の標準機能だけで動き、通信はしない。

  python3 warikan.py check  帳.json
  python3 warikan.py tap    帳.json -o タップ画面.html [--resume 結果.txt [--from 前の帳.json]]
  python3 warikan.py seisan 帳.json 結果.txt -o 精算ページ.html

帳.json の書き方は SKILL.md。うまくいけば終了コード0、確かめることがあれば1で、ページは作らない。
"""
import argparse
import html
import json
import re
import sys
import unicodedata
import zlib
from pathlib import Path

ASSETS = Path(__file__).resolve().parent.parent / "assets"
PARTS = 60  # 1円を60等分した整数で持つ。1〜6組のどの等分も誤差なく表せる
EVERY = "全員"


class Problem(Exception):
    """使う人に確かめることがあるときの知らせ"""


def yen(n):
    return f"{n:,}円"


# ---- 読み込みと点検 ----
SECRET = re.compile(
    r"T\d{13}|\d(?:[- ()]?\d){9,}|[*xX●•]{4}[- ]?\d{2,4}"
    r"|(?:番号|会員|カード|口座|顧客|お客様|ポイント|電話|携帯|TEL|FAX|☎|℡)[^\d]{0,8}\d(?:[- ()]{0,2}\d){3,}(?![\d,]*円)", re.I)


def text(value, what):
    s = " ".join(str(value if value is not None else "").split())
    if not s:
        raise Problem(f"{what}が空です。")
    if SECRET.search(unicodedata.normalize("NFKC", s)):
        raise Problem(f"{what}に、電話番号・会員番号・カード番号・登録番号のような数字があります。消してください：{s}")
    return s


def whole(value, what):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value) or abs(value) > 99_999_999:
        raise Problem(f"{what}は、円の整数で書いてください（いまの値：{value!r}）。")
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
    twice = sorted({n for n in names if names.count(n) > 1})
    if twice:
        raise Problem(f"{what}が重なっています：{'、'.join(twice)}。見分けがつく名前にしてください。")


def load_book(path):
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (ValueError, OSError) as e:
        raise Problem(f"帳のファイルを読めません：{e}")
    known(raw, ("title", "date", "groups", "shared_people", "slips"), "帳")
    title, date = text(raw.get("title"), "題名"), str(raw.get("date") or "")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        raise Problem("date は 2026-08-10 の形で書いてください。")

    rows = raw.get("groups") or []
    if not isinstance(rows, list) or not 2 <= len(rows) <= 6:
        raise Problem("割る組は2〜6にしてください。")
    groups, members = [], []
    for n, g in enumerate(rows, 1):
        known(g, ("name", "people"), f"{n}つ目の組")
        groups.append({"id": f"g{n}", "name": text(g.get("name"), f"{n}つ目の組の名前")})
        members.append([text(p, "人の名前") for p in g.get("people") or []])
    unique([g["name"] for g in groups], "組の名前")
    shared = [text(p, "人の名前") for p in raw.get("shared_people") or []]
    if any(members) or shared:  # 人の書かれていない組は、組の名前の1人とみなす
        members = [m or [g["name"]] for m, g in zip(members, groups)]
    pairs = [(p, g["id"]) for g, m in zip(groups, members) for p in m] + [(p, "*") for p in shared]
    unique([p for p, _ in pairs], "人の名前")
    if EVERY in [p for p, _ in pairs] + [g["name"] for g in groups]:
        raise Problem(f"「{EVERY}」は人や組の名前に使えません。")
    people = [{"id": f"p{n:02}", "name": p, "fam": g} for n, (p, g) in enumerate(pairs, 1)]
    group_id = {g["name"]: g["id"] for g in groups}
    who_id = {**group_id, **{p["name"]: p["id"] for p in people}}

    slips = raw.get("slips") or []
    if not isinstance(slips, list) or not slips:
        raise Problem("伝票がありません。")
    shops = [text(s.get("shop") if isinstance(s, dict) else None, "店の名前") for s in slips]
    labels = [f"{s}（{shops[:i + 1].count(s)}枚目）" if shops.count(s) > 1 else s for i, s in enumerate(shops)]
    unique(labels, "店の名前")
    items, extras, paid, picks = [], {}, {}, {}
    for slip, label in zip(slips, labels):
        known(slip, ("shop", "payer", "paid", "items", "extras"), label)
        if slip.get("paid") is None:
            raise Problem(f"{label}：支払額（paid）がありません。使う人に確かめてください。")
        paid[label] = whole(slip["paid"], f"{label}の支払額")
        extras[label] = []
        for x in slip.get("extras") or []:
            known(x, ("name", "amount", "rate"), f"{label}の税・割引など")
            name = text(x.get("name"), f"{label}の税・割引などの名前")
            extras[label].append({"name": name, "amount": whole(x.get("amount"), f"{label}「{name}」"), "rate": str(x.get("rate") or "")})
        if not slip.get("items"):
            raise Problem(f"{label}：品目がありません。")
        for x in slip["items"]:
            known(x, ("name", "price", "qty", "payer", "rate", "eaten"), f"{label}の品目")
            name = text(x.get("name"), f"{label}の品名")
            who = x.get("payer") or slip.get("payer")
            if who not in group_id:
                raise Problem(f"{label}「{name}」：会計した組が、割る組の中にありません（{who}）。")
            it = {"id": f"i{len(items) + 1:02}", "shop": label, "name": name, "price": whole(x.get("price"), f"{label}「{name}」の単価"),
                  "qty": count(x.get("qty", 1), f"{label}「{name}」の個数"), "payer": group_id[who], "rate": str(x.get("rate") or "")}
            items.append(it)
            eaten = x.get("eaten") or []
            if not isinstance(eaten, list) or len(eaten) > it["qty"] or not all(isinstance(u, list) for u in eaten):
                raise Problem(f"{label}「{name}」：eaten は、1個ごとの名前の一覧を、個数以内で書いてください。")
            for n, names in enumerate(eaten, 1):
                lost = [w for w in names if w != EVERY and w not in who_id]
                if lost:
                    raise Problem(f"{label}「{name}」：食べた人が名簿にありません：{'、'.join(map(str, lost))}")
                if names:
                    ids = [g["id"] for g in groups] if EVERY in names else [who_id[w] for w in names]
                    picks[f"{it['id']}_{n}"] = list(dict.fromkeys(ids))
    book = {"title": title, "date": date, "families": groups, "people": people, "items": items, "extras": extras, "paid": paid}
    book["picks"] = picks  # 先に聞いた分も帳の中身。ここが変わったら別の帳として扱う
    book["id"] = f"{zlib.crc32(json.dumps(book, ensure_ascii=False, sort_keys=True).encode()):08x}"
    book["expected"] = sum(paid.values())
    return book


# ---- 計算 ----
def spread(prices, amount):
    """伝票全体にかかる税や割引を、1個ずつの値段の割合で割り振る。端数は、余りの大きい品から1円ずつ（同じなら先の品）"""
    base = sum(prices)
    if base <= 0:
        raise Problem("税や割引を割り振る品の合計が0円以下です。")
    out = [p * amount // base for p in prices]
    order = sorted(range(len(prices)), key=lambda i: (-(prices[i] * amount % base), i))
    for i in order[: amount - sum(out)]:
        out[i] += 1
    return out


def check_rate(shop, x, mine, rows):
    """外税の額が、その税率の品の合計に見合うか。品の税率の取り違えに気づくため"""
    if "税" not in x["name"] or not re.fullmatch(r"\d+(\.\d+)?", x["rate"]) or float(x["rate"]) == 0:
        return
    others = [r["amount"] for r in rows if "税" not in r["name"]]  # 割引やサービス料は、税の前に引く店と後に引く店がある
    base, off, on = sum(it["price"] * it["qty"] for it in mine), sum(min(a, 0) for a in others), sum(max(a, 0) for a in others)
    rate, slack = float(x["rate"]) / 100, sum(it["qty"] for it in mine)  # 1個ごとに端数を処理する店もある
    if not (base + off) * rate - slack <= x["amount"] <= (base + on) * rate + slack:
        raise Problem(f"{shop}：税率{x['rate']}%の品の合計 {yen(base)} に対して、「{x['name']}」{yen(x['amount'])} が合いません。品ごとの税率を、レシートで確かめてください。")


def price_units(items, extras):
    """各品目に amounts（1個ずつの、税や割引を入れた額）を付ける"""
    for it in items:
        it["amounts"] = [it["price"]] * it["qty"]
    for shop, rows in extras.items():
        rated = {x["rate"] for x in rows if x["rate"]}
        bare = [it["name"] for it in items if it["shop"] == shop and rated and not it["rate"]]
        if bare:
            raise Problem(f"{shop}：税率（rate）の無い品があります：{'、'.join(bare)}。税のかからない品は \"0\" と書いてください。")
        for x in rows:
            mine = [it for it in items if it["shop"] == shop and (not x["rate"] or it["rate"] == x["rate"])]
            if not mine:
                raise Problem(f"{shop}：「{x['name']}」（税率 {x['rate'] or 'なし'}）にあたる品がありません。")
            try:
                adds = iter(spread([it["price"] for it in mine for _ in range(it["qty"])], x["amount"]))
            except Problem as e:
                raise Problem(f"{shop}：{e}")
            for it in mine:
                it["amounts"] = [a + next(adds) for a in it["amounts"]]
            check_rate(shop, x, mine, rows)


def slip_sums(items):
    sums = {}
    for it in items:
        sums[it["shop"]] = sums.get(it["shop"], 0) + sum(it["amounts"])
    return sums


def check_paid(book):
    sums, bad = slip_sums(book["items"]), []
    for shop, paid in book["paid"].items():
        gap = sums.get(shop, 0) - paid
        if gap:
            bad.append(f"{shop}：品目の合計 {yen(sums.get(shop, 0))} が、支払額 {yen(paid)} より {yen(abs(gap))} {'多い' if gap > 0 else '少ない'}")
    if bad:
        raise Problem("レシートと合いません。数字を作って合わせず、読めない所を使う人に確かめてください。\n" + "\n".join(bad))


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


def read_result(book, source, strict=True):
    """結果を帳に重ねて (帳, 選択) を返す。切れている・別の帳・知らないidのどれかなら Problem"""
    lines = [unicodedata.normalize("NFC", x.strip()) for x in source.replace("\r", "\n").split("\n")]
    lines = [x for x in lines if x and not x.startswith("```")]
    heads = [i for i, x in enumerate(lines) if HEAD.fullmatch(x)]
    if not heads:
        raise Problem("割り勘帳の結果が見つかりません（[割り勘帳 v1 …] の行が無い）。" + AGAIN)
    if len(heads) > 1:
        raise Problem("結果が2つ以上入っています。使うほうを1つだけにしてください。")
    book_id = HEAD.fullmatch(lines[heads[0]]).group(1)
    if book_id != book["id"]:
        raise Problem(f"別の帳の結果です（結果は {book_id}、この帳は {book['id']}）。画面を作ったときの帳.json を使ってください。帳を直したのなら、tap に --resume と --from 直す前の帳.json を付けて、選んだ分を引き継いだ画面を作り直します。")
    body = lines[heads[0] + 1:]
    end = next((i for i, x in enumerate(body) if TAIL.fullmatch(x)), None)
    if end is None:
        raise Problem("結果が途中で切れています（[おわり …] の行が無い）。" + AGAIN)
    size, crc = TAIL.fullmatch(body[end]).groups()
    body = body[:end]
    if len(body) != int(size) or f"{zlib.crc32(chr(10).join([book_id] + body).encode()):08x}" != crc:
        raise Problem("結果の一部が抜けているか、書き換わっています。貼られた文と、保存した文が同じか確かめてください。同じなら、" + AGAIN)

    fams = [g["id"] for g in book["families"]]
    items, people = {x["id"]: x for x in book["items"]}, {x["id"]: dict(x) for x in book["people"]}
    notes, rows, told, moved = [], {}, None, {}
    for line in body:
        kind, _, rest = line.partition(" ")
        if kind in ("品", "合計"):
            raise Problem("結果の中で品目や合計が変わっています。品目は画面では直せません。帳を直して、画面を作り直してください。")
        if kind == "人":
            try:
                x = json.loads(rest)
                assert re.fullmatch(r"[A-Za-z0-9]+", x["id"]) and x["id"] not in fams
            except (ValueError, KeyError, TypeError, AssertionError):
                raise Problem(f"結果の中に読めない行があります：{line}")
            if x.get("fam") not in fams + ["*"]:
                raise Problem(f"「{x.get('name')}」の組が、この帳にありません。")
            name, before = text(x.get("name"), "人の名前"), people.get(x["id"])
            notes.append(f"人「{name}」を追加" if not before else f"人「{before['name']}」を「{name}」に変更" if before["name"] != name else f"人「{name}」の組を変更")
            if not before or before["fam"] != x["fam"]:
                moved[name] = x["fam"]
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
            raise Problem(f"結果の中に読めない行があります：{line}")
    unique([p["name"] for p in people.values()], "人の名前")
    strange = [i for i in rows if i not in items] + sorted({w for r in rows.values() for u in r if u != "-" for w in u.split("+")} - set(people) - set(fams))
    if strange:
        raise Problem(f"この帳に無いidがあります：{'、'.join(strange)}")
    missing = [it["name"] for i, it in items.items() if len(rows.get(i, [])) != it["qty"]]
    if missing:
        raise Problem(f"個数の合わない品があります：{'、'.join(missing)}。" + AGAIN)

    now = {**book, "people": list(people.values()), "notes": notes, "moved": moved, "first": book["people"]}
    if strict:  # 直す前の帳は、合っていないから直すことがある
        check_paid(now)
    picks = {f"{i}_{n}": u.split("+") for i, r in rows.items() for n, u in enumerate(r, 1) if u != "-"}
    if told and told != [str(x) for x in compute(now, picks)["owe"]]:
        raise Problem("画面の計算と、この道具の計算が合いません。ページは作っていません。")
    return now, picks


def carry(old, picks, new):
    """直す前の帳の選択を、直した帳へ引き継ぐ。(新しい選択, 知らせ) を返す。引き継げない品は、未選択に戻して知らせる"""
    group = {g["name"]: g["id"] for g in new["families"]}
    old_group = {g["id"]: g["name"] for g in old["families"]}
    fam = {p["name"]: old_group.get(p["fam"], "*") for p in old["people"]}
    new_group = {g["id"]: g["name"] for g in new["families"]}
    fam_new = {p["name"]: new_group.get(p["fam"], "*") for p in new["people"]}
    for name in old["moved"]:  # 画面で足した・組を変えた人は、帳にも同じように書いてあること
        if fam_new.get(name) != fam[name]:
            place = "全部の組" if fam[name] == "*" else fam[name]
            raise Problem(f"画面で「{name}」が「{place}」になっています。新しい帳にも同じように書いてください。")
    who = {**group, **{p["name"]: p["id"] for p in new["people"]}}
    names = {**old_group, **{p["id"]: p["name"] for p in old["people"]}}
    before = {**{p["id"]: p["name"] for p in old["first"]}, **old_group}
    after = {**{p["id"]: p["name"] for p in new["people"]}, **new_group}

    pairs, rest_old, rest_new, notes = {}, list(old["items"]), list(new["items"]), []
    for keys in (("shop", "name"), ("name", "price", "qty"), ("shop", "price", "qty")):  # 同じ品 → 店名を直した品 → 品名を直した品
        groups = {}
        for side, items in enumerate((rest_old, rest_new)):
            for it in items:
                groups.setdefault(tuple(it[k] for k in keys), ([], []))[side].append(it)
        for a, b in groups.values():
            if len(a) != len(b) or (len(a) > 1 and keys[0:2] != ("shop", "name")):
                continue  # 数が違えば、どれがどれか決められない
            for x, y in zip(a, b):
                pairs[y["id"]] = x
                rest_old.remove(x)
                rest_new.remove(y)
                if (x["shop"], x["name"]) != (y["shop"], y["name"]):
                    notes.append(f"{x['shop']}「{x['name']}」の選択を、{y['shop']}「{y['name']}」に引き継ぎ")
    out = {}
    for it in new["items"]:
        src, lost = pairs.get(it["id"]), 0
        for u in range(1, it["qty"] + 1):
            slot = f"{it['id']}_{u}"
            pick = first = new["picks"].get(slot, [])
            if src and u <= src["qty"]:
                was = f"{src['id']}_{u}"
                if {after[i] for i in first} == {before[i] for i in old["picks"].get(was, [])}:  # 違えば、帳のほうで食べた人を直した
                    told = [names[i] for i in picks.get(was, [])]
                    if picks.get(was) == list(old_group):  # 全員は、組が増減しても全員
                        pick = list(new_group)
                    else:
                        pick = [who[x] for x in told] if all(x in who for x in told) else []
                    if first and pick and set(first) != set(pick):
                        notes.append(f"{it['shop']}「{it['name']}」{u}個目は、帳（{'、'.join(after[i] for i in first)}）でなく画面の選択（{'、'.join(after[i] for i in pick)}）を使用")
            if pick:
                out[slot] = pick
            else:
                lost += 1
        if lost:
            notes.append(f"{it['shop']}「{it['name']}」は、{lost}個がまだ")
    return out, notes


# ---- ページを作る ----
def fill(name, values):
    """ひな型の {{名前}} を1度だけ置き換える（中身に {{…}} があっても触らない）"""
    return re.sub(r"\{\{([A-Z]+)\}\}", lambda m: values[m.group(1)], (ASSETS / name).read_text(encoding="utf-8"))


def tap_page(book, resume):
    keys = ("id", "title", "date", "families", "people", "items", "extras", "paid", "picks")
    data = {k: book[k] for k in keys}
    data["items"] = [{k: v for k, v in it.items() if k != "amounts"} for it in book["items"]]
    if resume:
        data["resume"] = resume
    blob = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    for c in "<>&\u2028\u2029":  # </script> などで途中で終わらないようにする
        blob = blob.replace(c, f"\\u{ord(c):04x}")
    return fill("tap.html", {"TITLE": html.escape(book["title"]), "BOOK": blob})


def seisan_page(book, picks, c):
    e = html.escape
    adjusted = [f"{shop}の{x['name']} {yen(x['amount'])}" for shop, rows in book["extras"].items() for x in rows]
    fams = book["families"]
    ids, names = [g["id"] for g in fams], {x["id"]: x["name"] for x in fams + book["people"]}
    color = {g: f"c{n}" for n, g in enumerate(ids)}
    fam_of = {p["id"]: p["fam"] for p in book["people"]}
    size = len(ids)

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

    def included(shop):
        rows = book["extras"].get(shop)
        return f"（{'・'.join(x['name'] for x in rows)}を入れた額）" if rows else ""

    def by_shop(rows, tail=lambda u: "", right=None):
        """店の小見出しと、同じ品をまとめた一覧"""
        out = ""
        for shop, us in grouped(rows, lambda u: u["it"]["shop"]):
            out += f"<h4>{e(shop + included(shop))}</h4><ul>"
            for (_, t), same in grouped(us, lambda u: (u["it"]["id"], tail(u))):
                total = sum(u["amount"] for u in same)
                out += line(same[0]["it"]["name"] + t, right(total, same[0]) if right else yen(total), len(same))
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
        rows = "".join(line(same[0]["it"]["name"] + t, yen(sum(u["amount"] for u in same)), len(same)) for (_, t), same in grouped(whole_, lambda u: (u["it"]["id"], of_whom(u))))
        each = yen(total // size) if total % size == 0 else f"約{yen((total * 2 + size) // (size * 2))}"
        hito += f'<section class="band" style="padding-top:0"><div class="in"><h2><span>{everyone}</span><b>{yen(total)}</b></h2><ul class="com">{rows}{line("1組あたり", each)}</ul></div></section>'
    for n, g in enumerate(ids):
        own = [u for u in units if u["pay"] == [g]]
        some = [u for u in units if 1 < len(u["pay"]) < size and g in u["pay"]]
        own_sum = sum(u["amount"] for u in own)
        # 3つの足し算が、組の負担とぴったり合うように見せる。1円の調整は最後の項に入れる
        some_part = sum(u["amount"] * PARTS // len(u["pay"]) for u in some)
        some_sum = (some_part * 2 + PARTS) // (PARTS * 2) if whole_ else c["owe"][n] - own_sum
        terms = [t for t in ((f"食べた分 {yen(own_sum)}", own), (f"ほかの組と分けた分 {yen(some_sum)}", some), (f"{size}組で割る分 {yen(c['owe'][n] - own_sum - some_sum)}", whole_)) if t[1]]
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
        rows = ""
        for _, same in grouped(us, lambda u: u["it"]["id"]):
            it, chips = same[0]["it"], {}
            for u in same:
                if len(u["pay"]) == size:
                    key = ('class="all"', everyone if u["pick"] == ids else label(u["pick"]))
                elif len(u["pay"]) == 1:
                    key = (f'class="{color[u["pay"][0]]}"', label(u["pick"]))
                else:  # 何組かで分けた1個は、払う組の色で塗り分ける
                    w = 100 / len(u["pay"])
                    stops = ",".join(f"var(--{color[g]}) {w * i:.1f}% {w * (i + 1):.1f}%" for i, g in enumerate(u["pay"]))
                    key = (f'style="background:linear-gradient(90deg,{stops})"', label(u["pick"]))
                chips[key] = chips.get(key, 0) + 1
            tags = "".join(f'<i {k}>{e(t)}{f" ×{m}" if m > 1 else ""}</i>' for (k, t), m in chips.items())
            each = sorted({u["amount"] for u in same})
            small = f'<small>{"約" if len(each) > 1 else ""}{yen(each[0])} ×{it["qty"]}</small>' if it["qty"] > 1 else ""
            rows += f'<li><div><span>{e(it["name"])}</span><b>{yen(sum(u["amount"] for u in same))}</b></div><div><p>{tags}</p>{small}</div></li>'
        extra = book["extras"].get(shop)
        note = f'<p class="note">{money(e("、".join(x["name"] + " " + yen(x["amount"]) for x in extra)))}は、値段の割合で各品の額に入れてあります。</p>' if extra else ""
        mise += f'<section class="band shop"><div class="in"><h2><span>{e(shop)}</span><b>{yen(sum(u["amount"] for u in us))}</b></h2><ul>{rows}</ul>{note}</div></section>'

    y, m, d = map(int, book["date"].split("-"))
    pay = "".join(f'<div><span>{e(names[ids[a]])} → {e(names[ids[b]])}</span><b>{yen(x)}</b></div>' for a, b, x in c["pay"]) or "<div><span>お金のやりとりはありません</span></div>"
    split = "".join(f'<div class="{color[g]}" style="flex:{max(c["owe"][n], 0)} 1 auto"><span>{e(names[g])}</span><b>{yen(c["owe"][n])}</b></div>' for n, g in enumerate(ids))
    shops = "、".join(f"{s} {yen(v)}" for s, v in slip_sums(book["items"]).items())
    paid = "、".join(f"{names[g]} {yen(c['paid'][n])}" for n, g in enumerate(ids) if c["paid"][n])
    key = "".join(f'<i class="{color[g]}">{e(names[g])}</i>' for g in ids) + f'<i class="all">{everyone}</i>'
    return fill("seisan.html", {"TITLE": e(book["title"]), "DATE": f"{y}年{m}月{d}日", "PAY": pay, "TOTAL": yen(c["total"]), "SPLIT": split,
                                "SHOPS": money(e(shops)), "PAID": money(e(paid)), "NOTE": f'<p class="note">{money(e("、".join(adjusted)))}は、値段の割合で各品の額に入れてあります。</p>' if adjusted else "", "HITO": hito, "KEY": key, "MISE": mise})


# ---- 入口 ----
NOWRAP = re.compile(r"-?\d[\d,]*円")


def money(escaped):
    """金額の途中で折り返さないように包む（エスケープ済みの文に使う）"""
    return NOWRAP.sub(lambda m: f'<span class="yen">{m.group()}</span>', escaped)


def write(path, content):
    path = Path(path)
    if path.suffix.lower() != ".html":
        raise Problem("書き出す先は .html にしてください。")
    path.write_text(content, encoding="utf-8")
    print(f"作りました：{path}")


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="割り勘帳の道具")
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("check", help="品目の合計と支払額を確かめる").add_argument("book")
    tap = sub.add_parser("tap", help="食べた人をタップする画面を作る")
    tap.add_argument("book")
    tap.add_argument("-o", "--out", required=True)
    tap.add_argument("--resume", help="途中の結果。続きから選べる画面にする")
    tap.add_argument("--from", dest="old", help="帳を直したとき、結果を出した画面の、直す前の帳")
    seisan = sub.add_parser("seisan", help="結果から精算ページを作る")
    seisan.add_argument("book")
    seisan.add_argument("result")
    seisan.add_argument("-o", "--out", required=True)
    a = ap.parse_args()

    book = load_book(a.book)
    price_units(book["items"], book["extras"])
    check_paid(book)
    if a.command == "tap" and not a.resume:
        if a.old:
            raise Problem("--from は --resume と一緒に使います。")
        return write(a.out, tap_page(book, None))
    if a.command != "check":
        try:
            source = Path(a.result if a.command == "seisan" else a.resume).read_text(encoding="utf-8-sig")
        except (ValueError, OSError) as e:
            raise Problem(f"結果のファイルを読めません：{e}")
        origin = book
        if a.command == "tap" and a.old:
            origin = load_book(a.old)
            price_units(origin["items"], origin["extras"])
        now, picks = read_result(origin, source, origin is book)
        for x in now["notes"]:
            print(f"画面での変更：{x}")
    if a.command == "tap":
        people = now["people"]
        if origin is not book:
            people, (picks, lost) = book["people"], carry(now, picks, book)
            print("選択を新しい帳へ引き継ぎました。")
            for x in lost:
                print("・" + x)
        return write(a.out, tap_page(book, {"people": people, "picks": picks}))
    if a.command == "check":
        for shop, total in slip_sums(book["items"]).items():
            print(f"{shop}：品目の合計 {yen(total)} ＝ 支払額")
        print(f"合計 {yen(book['expected'])}、{len(book['items'])}品目・{sum(x['qty'] for x in book['items'])}個")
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
    write(a.out, seisan_page(now, picks, c))


if __name__ == "__main__":
    try:
        main()
    except Problem as e:
        print(f"確かめてください：{e}", file=sys.stderr)
        sys.exit(1)
