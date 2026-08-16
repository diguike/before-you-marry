#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""中国执行信息公开网（zxgk.court.gov.cn）综合查询自动化。

自动完成：建会话、取验证码、发查询、翻页、抓明细、结构化落盘、生成工作表。
不自动完成：识别验证码。验证码由使用本脚本的人自己看图输入。

数据流向：只有查询请求发往法院官网；结果、明细、工作表全部写在 --out 指定的本地目录，
不上传任何第三方服务，不调用任何打码接口，不带遥测。

页面字段为 2026 年 8 月实测。网站改版后本脚本会失效，改版后以实际页面为准。
"""

import argparse
import json
import os
import re
import sys
import time
from datetime import date

import requests

BASE = "https://zxgk.court.gov.cn/zhzxgk/"
SEARCH_URL = BASE + "searchZhcx.do"
DETAIL_URL = BASE + "detailZhcx.do"
CAPTCHA_URL = BASE + "captcha.do"
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
COURT_ALL = "全国法院（包含地方各级法院）"


# ---------- 会话与验证码 ----------

def _session(cookies=None):
    s = requests.Session()
    s.headers.update({"User-Agent": UA, "Referer": BASE})
    if cookies:
        s.cookies.update(cookies)
    return s


def _state_path(out):
    return os.path.join(out, ".session.json")


def cmd_prep(args):
    """建会话 + 取一张验证码，交给人读。"""
    os.makedirs(args.out, exist_ok=True)
    s = _session()
    r = s.get(BASE, timeout=30)
    r.raise_for_status()
    m = re.search(r'name="captchaId"[^>]*value="([0-9a-fA-F]+)"', r.text)
    if not m:
        sys.exit("没能从页面上取到 captchaId，网站可能已改版。请人工打开 " + BASE)
    cid = m.group(1)
    img = s.get(CAPTCHA_URL, params={"captchaId": cid, "random": str(time.time())},
                timeout=30)
    img.raise_for_status()
    png = os.path.join(args.out, "captcha.png")
    with open(png, "wb") as f:
        f.write(img.content)
    with open(_state_path(args.out), "w", encoding="utf-8") as f:
        json.dump({"cookies": s.cookies.get_dict(), "captchaId": cid,
                   "fetched_at": time.strftime("%Y-%m-%d %H:%M:%S")}, f,
                  ensure_ascii=False, indent=2)
    print("验证码图片：" + os.path.abspath(png))
    print("captchaId：" + cid)
    _ascii_preview(png)
    print("\n看清后运行：zxgk_run.py query --name 姓名 [--id 身份证号] "
          "--code 验证码 --out " + args.out)
    print("看不清就再跑一次 prep 换一张。验证码有时效，取回后请在几分钟内用掉。")


def _ascii_preview(png, width=100, height=22):
    """终端里的粗略预览。看不清是正常的，以 PNG 文件为准。"""
    try:
        from PIL import Image
    except ImportError:
        print("（未安装 Pillow，跳过终端预览，请直接打开上面的 PNG）")
        return
    im = Image.open(png).convert("L").resize((width, height))
    ramp = " .:-=+*#%@"
    px = im.load()
    print("\n--- 终端预览（模糊，以 PNG 为准）---")
    for y in range(height):
        print("".join(ramp[min(len(ramp) - 1, px[x, y] * len(ramp) // 256)]
                      for x in range(width)))
    print("--- 预览结束 ---")


# ---------- 查询 ----------

def cmd_query(args):
    st_path = _state_path(args.out)
    if not os.path.exists(st_path):
        sys.exit("没找到会话状态，先跑 prep。")
    with open(st_path, encoding="utf-8") as f:
        st = json.load(f)
    s = _session(st["cookies"])
    cid, code = st["captchaId"], args.code

    rows, page, total = [], 1, None
    while page <= args.max_pages:
        payload = {
            "pName": args.name,
            "pCardNum": args.id or "",
            "selectCourtId": "0",
            "pCode": code,
            "captchaId": cid,
            "searchCourtName": COURT_ALL,
            "selectCourtArrange": "1",
            "currentPage": str(page),
        }
        resp = s.post(SEARCH_URL, data=payload, timeout=30)
        text = resp.text.strip()
        if text == "error" or not text.startswith("["):
            if page == 1:
                sys.exit("查询被拒（多半是验证码错了或过期了）。重跑 prep 换一张验证码。\n"
                         "原始返回：" + text[:200])
            print("第 %d 页返回异常，可能是验证码已过期；已拿到的 %d 条先落盘。"
                  % (page, len(rows)), file=sys.stderr)
            break
        blk = resp.json()[0]
        batch = blk.get("result") or []
        total = blk.get("totalSize", 0)
        rows.extend(batch)
        print("第 %d 页：%d 条（总计 %s 条）" % (page, len(batch), total))
        if len(rows) >= (total or 0) or not batch:
            break
        page += 1
        time.sleep(args.delay)

    records = [{
        "pname": r.get("pname"),
        "case_code": r.get("caseCode"),
        "party_card_num": r.get("dePartyCardNum"),
        "case_create_time": _fmt_time(r.get("caseCreateTime")),
        "raw": r,
    } for r in rows]

    if args.detail and records:
        print("抓明细（复用同一个验证码）……")
        for i, rec in enumerate(records, 1):
            rec["detail"] = _fetch_detail(s, rec, cid, code, args)
            print("  %d/%d %s" % (i, len(records), rec["case_code"]))
            time.sleep(args.delay)

    out = {
        "query": {
            "name": args.name,
            "used_id_number": bool(args.id),
            "court_scope": COURT_ALL,
            "queried_at": date.today().isoformat(),
            "source": BASE,
        },
        "total_size": total,
        "records": records,
    }
    path = os.path.join(args.out, "zxgk-%s-%s.json" % (args.label or args.name,
                                                       date.today().isoformat()))
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print("\n落盘：" + os.path.abspath(path))
    print("命中 %s 条。" % (total if total is not None else len(records)))
    if not args.id:
        print("提醒：本次只用了姓名，结论只能写「在可排除范围内未发现明确匹配」，"
              "不能写「无记录」。")
    print("下一步：zxgk_run.py report --json %s" % path)


def _fmt_time(t):
    """站点返回的是 java.util.Date 序列化结构。"""
    if not isinstance(t, dict):
        return None
    try:
        return "%04d-%02d-%02d" % (t["year"] + 1900, t["month"] + 1, t["date"])
    except KeyError:
        return None


def _fetch_detail(s, rec, cid, code, args):
    payload = {
        "pnameNewDel": rec["pname"] or "",
        "cardNumNewDel": args.id or "",
        "j_captchaNewDel": code,
        "caseCodeNewDel": rec["case_code"] or "",
        "captchaIdNewDel": cid,
        "dePartyCardNumNewDel": rec["party_card_num"] or "",
    }
    r = s.post(DETAIL_URL, data=payload, timeout=30)
    if r.status_code != 200:
        return {"_error": "HTTP %d" % r.status_code}
    html = r.text
    raw_dir = os.path.join(args.out, "detail-html")
    os.makedirs(raw_dir, exist_ok=True)
    safe = re.sub(r"[^\w一-鿿-]", "_", rec["case_code"] or "unknown")
    with open(os.path.join(raw_dir, safe + ".html"), "w", encoding="utf-8") as f:
        f.write(html)
    return _parse_detail(html)


def _parse_detail(html):
    """明细页是「字段名 / 字段值」成对的表格。这里做通用抽取，
    抽不动就回退到原始 HTML（已存 detail-html/），人工看一眼即可。"""
    try:
        from bs4 import BeautifulSoup
    except ImportError:
        return {"_note": "未安装 beautifulsoup4，未解析，见 detail-html/"}
    soup = BeautifulSoup(html, "html.parser")
    fields = {}
    for tr in soup.find_all("tr"):
        cells = [c.get_text(strip=True) for c in tr.find_all(["th", "td"])]
        cells = [c for c in cells if c]
        for i in range(0, len(cells) - 1, 2):
            k, v = cells[i].rstrip("：:"), cells[i + 1]
            if k and k != v:
                fields[k] = v
    if not fields:
        return {"_note": "未能解析，见 detail-html/ 下的原始页面"}
    return fields


# ---------- 工作表 ----------

FIELD_ORDER = ["执行法院", "省份", "案号", "立案时间", "执行依据文号",
               "生效法律文书确定的义务", "被执行人的履行情况",
               "失信被执行人行为具体情形", "发布时间"]


def cmd_report(args):
    with open(args.json, encoding="utf-8") as f:
        data = json.load(f)
    q, recs = data["query"], data["records"]
    n = data.get("total_size") or len(recs)
    used = "姓名+身份证号" if q["used_id_number"] else "仅姓名"
    L = []
    a = L.append
    a("---\ntitle: 执行信息核查工作表（自动生成）\n---\n")
    a("# 执行信息核查工作表\n")
    a("配套章节：第 7 章　查债第一步：法院公开的四个执行库\n")
    a("> 本文件由 `public-records-run` 自动生成，只是把查询结果排好版。"
      "**判断部分（第四、六、八节）必须你自己填**，脚本不替你下结论。\n")
    a("## 一、基本信息\n")
    a("| 项目 | 内容 |\n|---|---|")
    a("| 查询日期 | %s |" % q["queried_at"])
    a("| 使用字段 | %s |" % used)
    a("| 执行法院范围 | %s |" % q["court_scope"])
    a("| 数据来源 | %s |" % q["source"])
    a("| 综合查询命中条数 | %s |\n" % n)
    a("## 二、四个子库单独复查（脚本没做，必须手动补）\n")
    a("综合查询与子库更新节奏不完全一致，第 7 章要求两者各跑一次。"
      "下面四行请手工查完再填：\n")
    a("| 库 | 结果 | 查询日期 |\n|---|---|---|")
    for lib in ["被执行人", "失信被执行人", "限制消费人员", "终本案件"]:
        a("| %s | □ 未发现　□ 命中 ___ 条 | |" % lib)
    a("")
    a("## 三、命中记录明细\n")
    if not recs:
        a("本次综合查询未返回记录。\n")
    for i, rec in enumerate(recs, 1):
        a("### 记录 %d：%s\n" % (i, rec.get("case_code") or "（无案号）"))
        a("| 字段 | 内容 |\n|---|---|")
        a("| 姓名/名称 | %s |" % (rec.get("pname") or ""))
        a("| 立案时间 | %s |" % (rec.get("case_create_time") or ""))
        d = rec.get("detail") or {}
        for k in FIELD_ORDER:
            if k in d:
                a("| %s | %s |" % (k, d[k]))
        for k, v in d.items():
            if k not in FIELD_ORDER and not k.startswith("_"):
                a("| %s | %s |" % (k, v))
        code = rec.get("case_code") or ""
        a("| 案号类型代字是否为「执恢」 | %s |" %
          ("**是**（曾终本后被恢复执行，含义更重）" if "执恢" in code else "否"))
        a("\n这条记录回答的是哪个问题（自己勾）：□ 偿债能力　□ 如何对待承诺\n")
    a("## 四、命中后按顺序问的三个问题\n")
    a("| # | 问题 | 对方的回答 | 我的判断（还缺什么信息） |\n|---|---|---|---|")
    a("| 1 | 这笔债现在是什么状态？ | | |")
    a("| 2 | 当时发生了什么？ | | |")
    a("| 3 | 打算怎么处理？ | | |\n")
    a("> 价值不在答案漂不漂亮，在于对方有没有一个具体的答案。谈话方法见第 20 章；"
      "若对方反应中出现威胁、恐吓或自伤表述，停止本流程，转第 14 章与附录 C。\n")
    a("## 五、交叉验证待办\n")
    for t in ["用企业公示系统核查名下企业（第 8 章）——终本 + 认缴未实缴 + 股权出质三者同现需重点关注",
              "确认是否为个人独资企业投资人或合伙企业普通合伙人（无限责任）",
              "确认是否为某公司法定代表人（公司被限高会传导到个人）",
              "人民法院公告网查送达公告与开庭公告（第 8 章）"]:
        a("- [ ] " + t)
    a("")
    a("## 六、重查时间线\n")
    a("| 时点 | 计划日期 | 实际查询日期 | 与上次相比 |\n|---|---|---|---|")
    a("| 第一次（建立基线） | | %s | — |" % q["queried_at"])
    a("| 大额资金动作之前 | | | |")
    a("| 领证前一到两周 | | | |\n")
    a("> 变化本身就是信息。半年内新增一条，比挂了五年的旧记录更值得关注。\n")
    a("## 七、本轮结论（按这个句式写，不要用别的）\n")
    strength = ("未发现记录" if q["used_id_number"] else "在可排除范围内未发现明确匹配")
    a("> 截至 %s，以 %s 在全国法院范围内查询，在被执行人、失信被执行人、"
      "限制消费人员、终本案件四个库中，%s。\n> 尚未覆盖的风险：民间借贷、对外担保、"
      "代持、诉讼中未进入执行的案件。\n"
      % (q["queried_at"], used, strength if n == 0 else "发现 %s 条记录" % n))
    if not q["used_id_number"]:
        a("**注意**：本次只用了姓名。只有姓名时不能写「无记录」，"
          "同名排除只能排除、不能确认。见第 7 章第三步。\n")
    a("## 八、这次查不到的东西（每次都要重读一遍）\n")
    for t in ["没起诉的债：民间借贷、亲友借款、未被追偿的担保责任",
              "诉讼中、判决未生效的：从纠纷到进入执行通常要一到两年",
              "已履行完毕后被删除的记录：当前无记录 ≠ 从来没有过",
              "公司作为被执行人时，个人不在库里，必须配合企业公示系统一起查"]:
        a("- " + t)
    a("\n---\n\n*本工作表仅作信息整理用途，不构成法律意见。涉及具体案件请咨询执业律师。*")
    md = "\n".join(L) + "\n"
    out = args.out or os.path.splitext(args.json)[0] + "-worksheet.md"
    with open(out, "w", encoding="utf-8") as f:
        f.write(md)
    print("工作表：" + os.path.abspath(out))


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    p1 = sub.add_parser("prep", help="建会话并取一张验证码")
    p1.add_argument("--out", default="./zxgk-out")
    p1.set_defaults(func=cmd_prep)

    p2 = sub.add_parser("query", help="用人读出来的验证码跑查询")
    p2.add_argument("--name", required=True, help="被执行人姓名/名称，需完整")
    p2.add_argument("--id", default="", help="身份证号，有就填，能大幅减少同名干扰")
    p2.add_argument("--code", required=True, help="你自己看图读出的验证码")
    p2.add_argument("--out", default="./zxgk-out")
    p2.add_argument("--label", default="", help="落盘文件名用的代号，默认用姓名")
    p2.add_argument("--max-pages", type=int, default=30)
    p2.add_argument("--delay", type=float, default=1.0, help="请求间隔秒数")
    p2.add_argument("--no-detail", dest="detail", action="store_false",
                    help="只取列表，不抓明细")
    p2.set_defaults(func=cmd_query, detail=True)

    p3 = sub.add_parser("report", help="把结果 JSON 渲染成执行信息核查工作表")
    p3.add_argument("--json", required=True)
    p3.add_argument("--out", default="")
    p3.set_defaults(func=cmd_report)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
