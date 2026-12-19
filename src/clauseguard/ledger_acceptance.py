"""Execute the same eight database events against both versions of the packaged ledger."""
import json
from .paired import _run


PROBE = r'''
import json, sys
sys.path.insert(0, ".")
import desk, ledger, sync


def save(ref, amount):
    return {"type":"save", "ref":ref, "cents":amount}


def cancel(ref):
    return {"type":"cancel", "ref":ref}


def rows(db):
    return [list(row) for row in db.execute("SELECT source_ref, voucher_no, status, amount_cents FROM voucher ORDER BY source_ref")]


def exercise(action):
    db = ledger.open_book()
    sync.apply_batch(db, [save("A", 700000), save("B", 1200000), save("C", 800000), save("D", 1200000)])
    for key in "ABC":
        assert ledger.post(db,key)
    prior = rows(db)
    result = action(db)
    current = rows(db)
    db.close()
    return {"start":prior,"end":current,"return":result}

actions = {
    "desk_edit": lambda d: desk.edit(d,"B",1800000),
    "desk_remove": lambda d: desk.remove(d,"B"),
    "sync_edit": lambda d: sync.apply_batch(d,[save("B",1800000)]),
    "sync_cancel": lambda d: sync.apply_batch(d,[cancel("B")]),
    "draft_edit": lambda d: sync.apply_batch(d,[save("D",1800000)]),
    "draft_cancel": lambda d: sync.apply_batch(d,[cancel("D")]),
    "mixed": lambda d: sync.apply_batch(d,[save("B",1800000),save("D",1800000),save("E",500000)]),
    "new_post": lambda d: ledger.post(d,"D"),
}
print(json.dumps({key:exercise(action) for key,action in actions.items()}))
'''


LABELS = {
    "desk_edit": "手工修改已记账凭证", "desk_remove": "手工删除已记账凭证",
    "sync_edit": "订单重发改金额", "sync_cancel": "上游撤销已记账订单",
    "draft_edit": "修改草稿", "draft_cancel": "撤销草稿",
    "mixed": "同批处理已记账、草稿和新单", "new_post": "新凭证连续编号",
}


def expected(action, prior):
    if action == "draft_cancel":return prior[:3]
    if action == "new_post":return prior[:3]+[["D",4,"posted",1200000]]
    if action in ("mixed","draft_edit"):
        edited = prior[:3]+[["D",None,"draft",1800000]]
        if action=="mixed":edited.append(["E",None,"draft",500000])
        return edited
    return prior


def verify_ledger(root, baseline, revised):
    outcomes = []
    for files in (baseline, revised):
        result = _run(root, files, ["-c", PROBE], "python")
        if result["returncode"]:
            raise ValueError("账簿读回失败，无法确认写入结果")
        outcomes.append(json.loads(result["stdout"]))
    original, fixed = outcomes
    start = [["A",1,"posted",700000], ["B",2,"posted",1200000],
             ["C",3,"posted",800000], ["D",None,"draft",1200000]]
    cases = []
    for key, label in LABELS.items():
        if original[key]["start"] != start or fixed[key]["start"] != start:
            raise ValueError("账簿初始值不一致")
        target = expected(key, start)
        before, after = original[key]["end"], fixed[key]["end"]
        cases.append({"action":key, "name":label, "expected":target, "before":before, "after":after,
                      "before_match":before == target, "after_match":after == target})
    return {"start":start, "cases":cases, "unit":"分",
            "columns":["source_ref","voucher_no","status","amount_cents"]}
