#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import argparse
import json
import os
import re
import time
import traceback
from pathlib import Path

import openai
from playwright.sync_api import Playwright, TimeoutError as PWTimeout, sync_playwright


BASE_DIR = Path(__file__).parent
CONFIG_PATH = BASE_DIR / "config.json"
DEBUG_DIR = BASE_DIR / "debug_output"
LOGIN_URL = (
    "https://passport.zhihuishu.com/login?"
    "service=https%3A%2F%2Fonlineservice-api.zhihuishu.com%2Fgateway%2Ff%2Fv1%2Flogin%2Fgologin%3F"
    "fromurl%3Dhttps%253A%252F%252Fonlineweb.zhihuishu.com%252Fonlinestuh5"
)
ACCOUNT_URL = "https://user.zhihuishu.com/zhsuser/account/new"

with open(CONFIG_PATH, encoding="utf-8") as _f:
    _cfg = json.load(_f)

API_KEY = os.environ.get("ZHS_API_KEY", _cfg["api_key"])
API_BASE = os.environ.get("ZHS_API_BASE", _cfg["api_base"])
MODEL = os.environ.get("ZHS_MODEL", _cfg["model"])
ANSWER_INTERVAL_SECONDS = int(os.environ.get("ZHS_ANSWER_INTERVAL", _cfg.get("answer_interval_seconds", 10)))

client = openai.OpenAI(
    api_key=API_KEY,
    base_url=API_BASE,
    timeout=30.0,
    max_retries=0,
)

FAST_TIMEOUT = 800
UI_TIMEOUT = 2500


class SubmissionLimitReached(RuntimeError):
    pass


def raise_for_platform_error(message: str):
    message = " ".join(message.split())
    if re.search(r"超过最大提交(数|数量|次数)|已达.*提交.*上限", message):
        raise SubmissionLimitReached(message)
    raise RuntimeError(f"平台拒绝发布：{message}")


def ai_answer(question: str, retry: int = 2) -> str:
    prompt = f"请用不超过30字直接回答下面的问题，不要解释过程：{question}"
    for attempt in range(retry + 1):
        try:
            ans = client.chat.completions.create(
                model=MODEL,
                messages=[{"role": "user", "content": prompt}],
                max_tokens=80,
            ).choices[0].message.content
            return ans.strip()
        except Exception:
            if attempt < retry:
                print(f"  ⚠ API 调用失败，重试 {attempt + 1}/{retry}...")
                time.sleep(1)
            else:
                raise


def login(page):
    page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=60000)
    input(">>> 登录并进入我的学堂后按回车 <<<")


def grab_courses(page):
    page.locator("dl dt").first.wait_for(state="attached", timeout=15000)
    cards = page.locator("dl dt")
    courses = []
    for i in range(cards.count()):
        card = cards.nth(i)
        try:
            name = card.locator(".courseName").first.text_content(timeout=UI_TIMEOUT).strip()
            qa_btn = card.locator('a:has-text("问答")')
            if qa_btn.count():
                courses.append((name, qa_btn))
        except Exception:
            continue
    print(f"共抓到 {len(courses)} 门课")
    return courses


def safe_close_page(page):
    try:
        if page and not page.is_closed():
            page.close()
    except Exception:
        pass


def close_dialogs(page):
    """关闭问答页引导层和普通弹窗。"""
    try:
        # 问答页首次进入会出现一层新手引导，优先点“下次再说”。
        for text in ("下次再说", "去看看"):
            btn = page.get_by_text(text, exact=True).first
            try:
                if btn.is_visible(timeout=500):
                    btn.click(timeout=1000)
                    page.wait_for_timeout(150)
                    return
            except Exception:
                pass

        # 有些引导层不是标准 el-dialog，用类名兜底关闭。
        guide = page.locator(".qaGuide:visible, .dialog-qaGuide:visible").first
        try:
            if guide.is_visible(timeout=300):
                page.keyboard.press("Escape")
                page.wait_for_timeout(100)
                return
        except Exception:
            pass

        visible_dialog = page.locator(".el-dialog__wrapper:visible").first
        if visible_dialog.is_visible(timeout=300):
            close_btn = visible_dialog.locator(".iconguanbi, .el-dialog__close").first
            if close_btn.count():
                close_btn.click(timeout=1000)
            else:
                page.keyboard.press("Escape")
    except Exception:
        pass


def wait_for_qa_home(page):
    page.wait_for_load_state("domcontentloaded", timeout=30000)
    page.wait_for_function(
        """() => document.querySelector('.question-list-container, .tab-container')""",
        timeout=45000,
    )
    for _ in range(3):
        close_dialogs(page)


def click_latest(page):
    try:
        close_dialogs(page)
        latest = page.locator(".tab-item", has_text="最新").first
        latest.click(timeout=3000)
        page.wait_for_timeout(300)
    except Exception:
        pass


def valid_name(value: str) -> str:
    value = " ".join(value.split())
    blocked = {
        "账号管理",
        "退出登录",
        "在线学堂",
        "智慧树",
        "学生首页",
        "安全设置",
        "个人信息",
    }
    if value in blocked:
        return ""
    if re.fullmatch(r"[\u4e00-\u9fa5A-Za-z0-9_-]{2,20}", value):
        return value
    return ""


def detect_names_from_account_page(context) -> set[str]:
    """打开账号管理页读取当前登录账号姓名。"""
    page = context.new_page()
    try:
        page.goto(ACCOUNT_URL, wait_until="domcontentloaded", timeout=30000)
        try:
            page.wait_for_load_state("networkidle", timeout=5000)
        except Exception:
            pass
        candidates = set(
            page.evaluate(
                """() => {
                    const result = new Set();
                    const valid = value => {
                        if (typeof value !== 'string') return;
                        value = value.trim();
                        if (/^[\\u4e00-\\u9fa5A-Za-z0-9_-]{2,20}$/.test(value)) {
                            result.add(value);
                        }
                    };
                    const nameKeys = /^(name|realName|userName|username|nickName|nickname|userNickName)$/i;
                    const walk = (value, depth = 0, seen = new Set()) => {
                        if (!value || depth > 5 || typeof value !== 'object' || seen.has(value)) return;
                        seen.add(value);
                        for (const [key, child] of Object.entries(value)) {
                            if (nameKeys.test(key)) valid(child);
                            if (typeof child === 'object') walk(child, depth + 1, seen);
                        }
                    };
                    for (const storageName of ['localStorage', 'sessionStorage']) {
                        try {
                            const storage = window[storageName];
                            for (let i = 0; i < storage.length; i++) {
                                const raw = storage.getItem(storage.key(i));
                                try { walk(JSON.parse(raw)); } catch (_) {}
                            }
                        } catch (_) {}
                    }
                    for (const key of Object.keys(window)) {
                        if (/user|login|account|student/i.test(key)) {
                            try { walk(window[key], 0); } catch (_) {}
                        }
                    }
                    const labelPattern = /(姓名|真实姓名|昵称|用户名|账号名)[:：]?\\s*([\\u4e00-\\u9fa5A-Za-z0-9_-]{2,20})/g;
                    const bodyText = document.body.innerText || '';
                    for (const match of bodyText.matchAll(labelPattern)) valid(match[2]);
                    document.querySelectorAll('input, .el-input__inner').forEach(el => {
                        valid(el.value);
                        valid(el.getAttribute('value'));
                    });
                    return [...result];
                }"""
            )
        )
        return {name for name in (valid_name(item) for item in candidates) if name}
    finally:
        safe_close_page(page)


def detect_current_user_names(page, context=None) -> set[str]:
    """从网页自动识别当前昵称。优先账号管理页，再用问答页状态和“我的提问”兜底。"""
    account_names = set()
    if context is not None:
        try:
            account_names = detect_names_from_account_page(context)
        except Exception as exc:
            print(f"⚠ 账号管理页识别失败，改用问答页兜底：{exc}")

    candidates = set(
        page.evaluate(
            """() => {
                const result = new Set();
                const nameKeys = /^(name|userName|username|realName|nickName|nickname|userNickName)$/i;
                const valid = value => {
                    if (typeof value !== 'string') return;
                    value = value.trim();
                    if (/^[\\u4e00-\\u9fa5A-Za-z0-9_-]{2,20}$/.test(value)) result.add(value);
                };
                const walk = (value, depth = 0, seen = new Set()) => {
                    if (!value || depth > 5 || typeof value !== 'object' || seen.has(value)) return;
                    seen.add(value);
                    for (const [key, child] of Object.entries(value)) {
                        if (nameKeys.test(key)) valid(child);
                        if (typeof child === 'object') walk(child, depth + 1, seen);
                    }
                };
                for (const storageName of ['localStorage', 'sessionStorage']) {
                    try {
                        const storage = window[storageName];
                        for (let i = 0; i < storage.length; i++) {
                            const raw = storage.getItem(storage.key(i));
                            try { walk(JSON.parse(raw)); } catch (_) {}
                        }
                    } catch (_) {
                    }
                }
                for (const key of Object.keys(window)) {
                    if (/user|login|account|student/i.test(key)) {
                        try { walk(window[key], 0); } catch (_) {}
                    }
                }
                document.querySelectorAll('.right, .user-list, .user-info').forEach(el => {
                    el.innerText.split(/\\s+/).forEach(valid);
                });
                return [...result];
            }"""
        )
    )

    # 只接受与问题列表作者完全匹配的候选值，排除页面菜单和学校名称。
    authors = set()
    cards = question_cards(page)
    for i in range(cards.count()):
        author = card_author(cards.nth(i))
        if author:
            authors.add(author)
    names = {name for name in candidates if name in authors}

    if account_names:
        names.update(account_names & authors)

    if not names:
        my_question_names = detect_names_from_my_questions(page)
        matched = my_question_names & account_names
        names = matched or my_question_names

    if account_names and names:
        matched = names & account_names
        if matched:
            names = matched

    if not names:
        raise RuntimeError(
            "无法从网页自动识别本人昵称；为避免回答自己的问题，已停止自动回答"
        )
    print(f"网页识别本人昵称：{', '.join(sorted(names))}")
    return names


def detect_names_from_my_questions(page) -> set[str]:
    """切到“我的提问”读取问题作者，再切回“最新”。"""
    names = set()
    try:
        page.get_by_text("我的提问", exact=True).click(timeout=1500)
        page.wait_for_timeout(800)
        cards = question_cards(page)
        for i in range(min(cards.count(), 10)):
            author = card_author(cards.nth(i))
            if author:
                names.add(author)
        click_latest(page)
    except Exception:
        try:
            click_latest(page)
        except Exception:
            pass
    return names


def question_cards(page):
    # 只取问题列表最外层卡片，避免把卡片里的“举报”等嵌套 li 当成问题。
    return page.locator(
        ".question-list-container .el-scrollbar__view > ul > li:not(.assist-item)"
    )


def get_card_text(card) -> str:
    try:
        return " ".join(card.inner_text(timeout=FAST_TIMEOUT).split())
    except Exception:
        return ""


def normalize_question_key(text: str) -> str:
    """生成稳定去重 key，去掉作者、时间、回答数等动态内容。"""
    text = " ".join(text.split())
    text = re.sub(r"\d+\s*(回答|围观|评论)", " ", text)
    # 列表卡片通常是：作者 学校 时间 问题。去掉时间之前的作者/学校。
    text = re.sub(
        r"^.*?(刚刚|\d+\s*分钟前|\d+\s*小时前|\d+\s*月\d+\s*日|\d{1,2}:\d{2})",
        " ",
        text,
    )
    # 优先取从第一个问题句开始的正文，避免把作者学校纳入 key。
    match = re.search(r"([\u4e00-\u9fa5A-Za-z0-9][^。！？?]*[？?].*)", text)
    if match:
        text = match.group(1)
    text = re.sub(r"[^\u4e00-\u9fa5a-zA-Z0-9？?]", "", text)
    return text[:120]


def card_author(card) -> str:
    loc = card.locator(
        ".user-school-container .user-name, .user-container .user-name, .user-name"
    ).first
    try:
        return " ".join(loc.inner_text(timeout=FAST_TIMEOUT).split())
    except Exception:
        pass
    return ""


def next_question_card(page, seen: set[str], self_names: set[str]):
    cards = question_cards(page)
    for i in range(cards.count()):
        card = cards.nth(i)
        text = get_card_text(card)
        key = normalize_question_key(text)
        if not text or "课程问答小助手" in text:
            continue
        if key and key in seen:
            continue
        author = card_author(card)
        if is_self_author(author, self_names):
            print(f"跳过本人问题：{author} - {text[:40]}")
            if key:
                seen.add(key)
            continue
        return card, text, key
    return None, "", ""


def open_question(card, list_page):
    try:
        close_dialogs(list_page)
        with list_page.expect_popup(timeout=6000) as popup_info:
            card.click(timeout=3000)
        detail = popup_info.value
        detail.wait_for_load_state("domcontentloaded", timeout=30000)
        return detail
    except PWTimeout:
        # 有时 SPA 可能当前页跳转，保留兜底；当前页面未跳转时由调用方判定失败。
        return None


def extract_question(detail_page) -> str:
    candidates = detail_page.locator(
        ".question-content span, .question-content, .question-title"
    )
    for i in range(min(candidates.count(), 6)):
        loc = candidates.nth(i)
        try:
            text = loc.text_content(timeout=FAST_TIMEOUT).strip()
            if text:
                return clean_question_text(text)
        except Exception:
            pass

    # 兜底：取页面中较像问题的一段文本。
    text = detail_page.locator("body").inner_text(timeout=UI_TIMEOUT)
    for line in text.splitlines():
        line = line.strip()
        if line.endswith(("?", "？")) and 5 <= len(line) <= 120:
            return line
    raise RuntimeError("未找到问题正文")


def clean_question_text(text: str) -> str:
    """清除详情页问题正文后附带的回答数、围观和举报等操作文字。"""
    text = " ".join(text.split())
    text = re.sub(r"\s+\d+\s*回答.*$", "", text)
    text = re.sub(r"\s+(围观|举报)(\s+.*)?$", "", text)
    return text.strip()


def detail_author(detail_page) -> str:
    loc = detail_page.locator(
        ".question-user .user-name, .user-container .user-name, .user-name"
    ).first
    try:
        return " ".join(loc.inner_text(timeout=FAST_TIMEOUT).split())
    except Exception:
        pass
    return ""


def is_self_author(author: str, self_names: set[str]) -> bool:
    author = " ".join(author.split())
    return bool(author and author in self_names)


def find_answer_button(detail_page):
    btn = detail_page.locator(".answer-btn:visible").first
    try:
        btn.wait_for(state="visible", timeout=UI_TIMEOUT)
        return btn
    except Exception as exc:
        fallback = detail_page.get_by_text("我来回答", exact=True).first
        try:
            if fallback.count() and fallback.is_visible():
                return fallback
        except Exception:
            pass
        raise RuntimeError("未找到可见的「我来回答」按钮") from exc


def answer_textbox(detail_page):
    textbox = detail_page.locator(
        'textarea[placeholder="请输入您的回答"]:visible, textarea:visible'
    ).first
    try:
        textbox.wait_for(state="visible", timeout=UI_TIMEOUT)
        return textbox
    except Exception as exc:
        raise RuntimeError("未找到可见的回答输入框") from exc


def find_publish_button(detail_page):
    # 回答弹窗不是 Element UI 的 el-dialog，不能限定在 el-dialog__wrapper 内。
    candidates = [
        detail_page.locator(".up-btn.set-btn:visible").first,
        detail_page.locator(".set-btn:visible").first,
        detail_page.get_by_text("立即发布", exact=True).first,
    ]
    deadline = time.monotonic() + UI_TIMEOUT / 1000
    while time.monotonic() < deadline:
        for btn in candidates:
            try:
                if btn.count() and btn.is_visible():
                    return btn
            except Exception:
                pass
        detail_page.wait_for_timeout(100)
    raise RuntimeError("未找到可见的立即发布按钮")


def click_publish(detail_page):
    try:
        find_publish_button(detail_page).click(timeout=3000)
    except Exception as exc:
        DEBUG_DIR.mkdir(exist_ok=True)
        detail_page.screenshot(path=DEBUG_DIR / "answer_publish_failed.png", full_page=True)
        raise RuntimeError(f"未找到可见的立即发布按钮，已保存截图：{DEBUG_DIR / 'answer_publish_failed.png'}") from exc

def wait_for_publish_result(detail_page) -> bool:
    """只在页面确认回答发布完成后返回 True。"""
    deadline = time.monotonic() + 3
    hidden_since = None
    while time.monotonic() < deadline:
        try:
            if detail_page.locator("#captchaYidun:visible, .t-mask:visible").count():
                raise RuntimeError("检测到人机验证，发布未确认")
            error = detail_page.locator(".el-message--error:visible").first
            if error.count():
                raise_for_platform_error(error.inner_text(timeout=FAST_TIMEOUT))
            if detail_page.locator(".el-message--success:visible").count():
                return True
            visible_publish = detail_page.locator(
                ".up-btn.set-btn:visible, .set-btn:visible"
            )
            if not visible_publish.count():
                hidden_since = hidden_since or time.monotonic()
                if time.monotonic() - hidden_since >= 0.5:
                    return True
            else:
                hidden_since = None
        except RuntimeError:
            raise
        except Exception:
            pass
        detail_page.wait_for_timeout(100)
    return False


def answer_one_question(detail_page, self_names: set[str], dry_run=False):
    author = detail_author(detail_page)
    if is_self_author(author, self_names):
        print(f"跳过本人详情页问题：{author}")
        return False, ""

    question = extract_question(detail_page)
    question_key = normalize_question_key(question)
    print(f"问题：{question}")

    # 先确认问题可回答并成功打开输入框，再调用 AI，避免浪费 token。
    answer_btn = find_answer_button(detail_page)
    answer_btn.click(timeout=3000)
    textbox = answer_textbox(detail_page)
    find_publish_button(detail_page)

    answer = "测试回答：本题需要结合课程知识点进行理解。" if dry_run else ai_answer(question)
    print(f"答案：{answer}")

    textbox.click()
    textbox.fill(answer)
    if dry_run:
        print("✔ dry-run 已填入，未发布")
        return True, question_key

    click_publish(detail_page)
    if not wait_for_publish_result(detail_page):
        raise RuntimeError("点击发布后未检测到成功状态，不计入成功")
    print("✔ 已提交")
    return True, question_key


def answer_course(list_page, course: str, limit: int, dry_run=False):
    wait_for_qa_home(list_page)
    click_latest(list_page)
    self_names = detect_current_user_names(list_page, list_page.context)
    seen = set()
    success = 0
    empty_rounds = 0
    open_failures: dict[str, int] = {}

    while success < limit:
        try:
            close_dialogs(list_page)
            card, card_text, card_key = next_question_card(list_page, seen, self_names)
            if not card:
                empty_rounds += 1
                print("⚠ 当前列表没有更多可处理的问题，尝试滚动加载...")
                for _ in range(3):
                    list_page.locator(".question-list-container .el-scrollbar__wrap").evaluate(
                        "el => el.scrollTop = el.scrollHeight"
                    )
                    list_page.wait_for_timeout(600)
                    close_dialogs(list_page)
                    card, card_text, card_key = next_question_card(list_page, seen, self_names)
                    if card:
                        break
                if not card:
                    if empty_rounds >= 3:
                        DEBUG_DIR.mkdir(exist_ok=True)
                        list_page.screenshot(path=DEBUG_DIR / "answer_list_empty.png", full_page=True)
                        print(f"⚠ 连续找不到问题，已保存截图：{DEBUG_DIR / 'answer_list_empty.png'}")
                    break
            empty_rounds = 0

            print(f"[{success + 1}/{limit}] 打开问题：{card_text[:60]}")
            detail = open_question(card, list_page)
            if detail is None:
                failures = open_failures.get(card_key, 0) + 1
                open_failures[card_key] = failures
                if failures >= 2 and card_key:
                    seen.add(card_key)
                    print("⚠ 连续两次未打开问题详情，本轮跳过")
                else:
                    print("⚠ 未打开问题详情，将重试一次")
                continue

            try:
                if card_key:
                    seen.add(card_key)
                answered, question_key = answer_one_question(detail, self_names, dry_run=dry_run)
                if question_key:
                    seen.add(question_key)
                if answered:
                    success += 1
                    if not dry_run:
                        print(f"等待 {ANSWER_INTERVAL_SECONDS} 秒后继续...")
                        time.sleep(ANSWER_INTERVAL_SECONDS)
            except SubmissionLimitReached:
                raise
            except Exception as exc:
                try:
                    failed_key = normalize_question_key(extract_question(detail))
                    if failed_key:
                        seen.add(failed_key)
                except Exception:
                    pass
                DEBUG_DIR.mkdir(exist_ok=True)
                try:
                    detail.screenshot(path=DEBUG_DIR / "answer_detail_failed.png", full_page=True)
                except Exception:
                    pass
                print(f"异常：{exc}")
            finally:
                safe_close_page(detail)

        except SubmissionLimitReached:
            raise
        except Exception:
            print("\n[!] 流程异常：", traceback.format_exc())
            break

    return success


def run(playwright: Playwright, dry_run=False) -> None:
    browser = playwright.chromium.launch(headless=False)
    context = browser.new_context()
    context.set_default_timeout(5000)
    context.set_default_navigation_timeout(30000)
    page = context.new_page()

    try:
        login(page)
        courses = grab_courses(page)
        if not courses:
            print("❌ 未检测到任何课程，请检查是否已登录到我的学堂")
            return

        input(">>> 确认开始自动回答？按回车继续 <<<")

        for name, qa_btn in courses:
            print(f"\n===== 开始回答《{name}》 =====")
            while True:
                try:
                    n = int(input(f"请输入《{name}》要回答的次数（0 表示跳过）："))
                    if n < 0:
                        raise ValueError
                    break
                except ValueError:
                    print("请输入非负整数！")
            if n == 0:
                print("已跳过本课")
                continue

            with page.expect_popup(timeout=15000) as qa_info:
                qa_btn.click()
            qa_page = qa_info.value

            try:
                count = answer_course(qa_page, name, n, dry_run=dry_run)
                print(f"《{name}》完成 {count}/{n} 个回答")
            finally:
                safe_close_page(qa_page)

        print("\n全部课程回答完成！")
    except SubmissionLimitReached as exc:
        print(f"\n⛔ 已达到平台最大提交数，停止脚本：{exc}")
    except KeyboardInterrupt:
        print("\n>>> 用户退出 <<<")
    finally:
        try:
            context.close()
        except Exception:
            pass
        try:
            browser.close()
        except Exception:
            pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="只填入回答，不点击发布")
    args = parser.parse_args()
    with sync_playwright() as pw:
        run(pw, dry_run=args.dry_run)
