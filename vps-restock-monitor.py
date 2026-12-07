#!/usr/bin/env python3
"""
DMIT + BWG 特价机补货监控 -> 微信推送
只用 Python 标准库，不用装任何依赖。

监控源（第三方库存站，每几分钟更新一次）：
  DMIT: https://stock.dmitea.com
  BWG:  https://stock.bwh91.com
只在「无货 -> 有货」变化时推送一次，不会每轮都刷屏。

推送渠道（三选一或多选，填环境变量即可，密钥只留在本机）：
  1) ServerChan（推荐，最简单，直接推到微信服务号「方糖」）
     注册：https://sct.ftqq.com 微信扫码登录 -> SendKey 页面复制 SCT 开头的密钥
     免费每天 5 条，补货提醒只在变有货时推 1 条，够用。
     export SERVERCHAN_SENDKEY='SCT...'
  2) WxPusher
     注册：https://wxpusher.zjiecode.com/admin/ 微信扫码登录 -> 创建应用 -> 复制 appToken
     关注公众号 wxpusher -> 我的 -> 我的UID 复制 UID
     建议同时装 WxPusher 客户端提高到达率，微信通道现在是补充渠道。
     export WXPUSHER_APPTOKEN='AT_...' WXPUSHER_UID='UID_...'
  3) 企业微信群机器人（免费、无条数限制，消息可同步到个人微信）
     企业微信 App 注册企业（免费，不用营业执照）-> 建一个只有自己的群
     -> 群设置 -> 添加群机器人 -> 复制 Webhook 地址
     个人微信接收：企业微信 App -> 我的企业 -> 微信插件 -> 用个人微信扫码绑定
     export WECOM_WEBHOOK='https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=...'

用法：
  python3 vps-restock-monitor.py --check-once     # 只查一次，不推送（先看状态）
  python3 vps-restock-monitor.py --test-push      # 发一条测试推送到微信
  python3 vps-restock-monitor.py --loop           # 常驻循环，默认每 120 秒查一次
  python3 vps-restock-monitor.py --loop --interval 60

  也可以用 cron 每 2 分钟跑一次 --check-once，状态存在同目录的 .vps-restock-state.json，
  只有状态变化时才推送，所以 cron 方式也不会刷屏。

  GitHub Actions（电脑不用开）：把这个文件放进公开仓库，SendKey 等放进
  Settings -> Secrets and variables -> Actions，工作流每 10 分钟跑一次 --check-once。

目标机型（按 Kanvi 2026-12-04 的结论）：
  DMIT 蹲 EB Wee / EB Corona，顺带 Pro Wee / EB Intro
  BWG 蹲限量版：DC99 / DC1 / DC6 / DC9 / FMT 系列
  改目标：直接改下面的 TARGETS 列表，PID 以库存站页面为准。
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

DMIT_URL = "https://stock.dmitea.com"
BWG_URL = "https://stock.bwh91.com"
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".vps-restock-state.json")

# (来源, 产品名关键词, PID) —— PID 是库存站页面上的唯一标识，比名字更稳
TARGETS = [
    ("DMIT", "EB Wee", "73372a5d"),
    ("DMIT", "EB Corona", "9ca69fff"),
    ("DMIT", "Pro Wee", "587bce30"),
    ("DMIT", "EB Intro", "3314d516"),
    ("BWG", "DC99-Minibox", "151"),
    ("BWG", "DC99-Bigerbox", "a35bd75e"),
    ("BWG", "DC99-Powerbox", "d25a3708"),
    ("BWG", "DC1-BiggerboxPro", "0931b460"),
    ("BWG", "DC1-MegaboxPro", "a29e7b6e"),
    ("BWG", "DC6-Plan", "a7034163"),
    ("BWG", "DC9-Plan", "2ee89eac"),
    ("BWG", "FMT-Minichicken", "158"),
]

HEADERS = {"User-Agent": "Mozilla/5.0 (VPS restock monitor; personal use)"}


def fetch(url, timeout=20):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", errors="ignore")


def parse_stock(html):
    """解析库存站表格：返回 {PID: (产品名, 是否有货)}。
    原始 HTML 每行是：
      <div class="product-name">洛杉矶 EB Wee-$39.9 </div>
      <div class="time-info">PID: 73372a5d</div>
      ...
      <span class="status-badge status-out-of-stock">❌ 无货</span>
    或 status-in-stock / ✅ 有货。"""
    out = {}
    row_re = re.compile(
        r'<div class="product-name">\s*(.*?)\s*</div>\s*'
        r'<div class="time-info">PID:\s*([0-9a-zA-Z]+)\s*</div>'
        r".*?"
        r'<span class="status-badge[^"]*">\s*(✅|❌)',
        re.S,
    )
    for m in row_re.finditer(html):
        name = re.sub(r"<[^>]+>", "", m.group(1)).strip()
        pid = m.group(2).strip()
        out[pid] = (name, m.group(3) == "✅")
    return out


def check_once():
    results = {}  # key "DMIT/EB Wee" -> (name, in_stock, url)
    for url, source in ((DMIT_URL, "DMIT"), (BWG_URL, "BWG")):
        try:
            stock = parse_stock(fetch(url))
        except Exception as e:
            print(f"[{source}] 拉取失败 {url}: {e}", file=sys.stderr)
            continue
        for src, label, pid in TARGETS:
            if src != source:
                continue
            if pid in stock:
                name, in_stock = stock[pid]
                results[f"{source}/{label}"] = (name, in_stock, url)
            else:
                print(f"[{source}/{label}] PID {pid} 在库存站页面没找到，可能已下架/改名", file=sys.stderr)
    return results


def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def push_wechat(title, body):
    """三条通道各试一次，返回成功通道列表。密钥绝不打印完整值。"""
    ok = []
    # 1) ServerChan
    key = os.environ.get("SERVERCHAN_SENDKEY", "").strip()
    if key:
        try:
            data = urllib.parse.urlencode({"title": title[:32], "desp": body}).encode()
            req = urllib.request.Request(
                f"https://sctapi.ftqq.com/{key}.send",
                data=data,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            with urllib.request.urlopen(req, timeout=15) as r:
                resp = json.loads(r.read().decode())
            # 成功判定是业务码 code == 0，不是 HTTP 200
            if str(resp.get("code")) == "0":
                ok.append("ServerChan")
            else:
                print(f"[ServerChan] 失败：{resp}", file=sys.stderr)
        except Exception as e:
            print(f"[ServerChan] 失败：{e}", file=sys.stderr)
    # 2) WxPusher
    token = os.environ.get("WXPUSHER_APPTOKEN", "").strip()
    uid = os.environ.get("WXPUSHER_UID", "").strip()
    if token and uid:
        try:
            payload = json.dumps(
                {"appToken": token, "content": f"{title}\n{body}", "contentType": 1, "uids": [uid]}
            ).encode()
            req = urllib.request.Request(
                "https://wxpusher.zjiecode.com/api/send/message",
                data=payload,
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=15) as r:
                resp = json.loads(r.read().decode())
            if resp.get("code") == 1000:
                ok.append("WxPusher")
            else:
                print(f"[WxPusher] 失败：{resp}", file=sys.stderr)
        except Exception as e:
            print(f"[WxPusher] 失败：{e}", file=sys.stderr)
    # 3) 企业微信群机器人
    webhook = os.environ.get("WECOM_WEBHOOK", "").strip()
    if webhook:
        try:
            payload = json.dumps(
                {"msgtype": "text", "text": {"content": f"{title}\n{body}"}},
                ensure_ascii=False,
            ).encode()
            req = urllib.request.Request(
                webhook, data=payload, headers={"Content-Type": "application/json"}
            )
            with urllib.request.urlopen(req, timeout=15) as r:
                resp = json.loads(r.read().decode())
            if resp.get("errcode") == 0:
                ok.append("WeCom")
            else:
                print(f"[WeCom] 失败：{resp}", file=sys.stderr)
        except Exception as e:
            print(f"[WeCom] 失败：{e}", file=sys.stderr)
    return ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check-once", action="store_true")
    ap.add_argument("--test-push", action="store_true")
    ap.add_argument("--loop", action="store_true")
    ap.add_argument("--interval", type=int, default=120)
    args = ap.parse_args()

    if args.test_push:
        ok = push_wechat(
            "补货监控测试",
            "这是 DMIT/BWG 补货监控的测试推送。\n收到这条说明微信通道通了，之后有货才会再推。",
        )
        print("推送成功：" + "、".join(ok) if ok else "没有配置任何推送渠道，或全部失败。请先设置 SERVERCHAN_SENDKEY / WXPUSHER_APPTOKEN+UID / WECOM_WEBHOOK。")
        return 0

    def one_round():
        results = check_once()
        first_run = not os.path.exists(STATE_FILE)
        prev = load_state()
        newly_in_stock = []
        new_state = dict(prev)
        for key, (name, in_stock, url) in sorted(results.items()):
            print(f"{'✅ 有货' if in_stock else '❌ 无货'}  {key}  {name}")
            was = prev.get(key)
            new_state[key] = in_stock
            if in_stock and was is not True:
                newly_in_stock.append((key, name, url))
        save_state(new_state)
        if first_run:
            # 首次运行只建立基线，不推送，避免把本来就有货的款当成新补货
            print("首次运行，已建立基线，不推送。之后只有「无货 -> 有货」才推。")
            return 0
        if newly_in_stock:
            lines = []
            for key, name, url in newly_in_stock:
                lines.append(f"✅ {key} {name} 有货了！\n购买/库存页：{url}")
            body = "\n\n".join(lines) + "\n\n窗口最短只有 2 小时，看到就尽快下单，先确认账号和支付方式已准备好。"
            title = "DMIT/BWG 补货提醒"
            ok = push_wechat(title, body)
            print(f"已推送到微信（{ '、'.join(ok) if ok else '无可用渠道，未推送' }）：{', '.join(k for k, _, _ in newly_in_stock)}")
        else:
            print("没有新补货，不推送。")
        return 0

    if args.loop:
        print(f"开始常驻监控，每 {args.interval} 秒查一次，Ctrl+C 停止。")
        while True:
            try:
                one_round()
            except Exception as e:
                print(f"本轮异常：{e}", file=sys.stderr)
            time.sleep(args.interval)
    else:
        return one_round()


if __name__ == "__main__":
    raise SystemExit(main())
