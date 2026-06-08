#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import argparse, json, openai, time, re, os
from pathlib import Path
from playwright.sync_api import Playwright, sync_playwright

# 加载配置
_config_path = Path(__file__).parent / "config.json"
with open(_config_path, encoding="utf-8") as _f:
    _cfg = json.load(_f)

API_KEY = os.environ.get("ZHS_API_KEY", _cfg["api_key"])
API_BASE = os.environ.get("ZHS_API_BASE", _cfg["api_base"])
MODEL = os.environ.get("ZHS_MODEL", _cfg["model"])
client = openai.OpenAI(
    api_key=API_KEY,
    base_url=API_BASE,
    timeout=30.0,
    max_retries=0,
)

MAX_RETRY = 3  # 生成问题最大重试次数
DEBUG_DIR = Path(__file__).parent / "debug_output"
ASK_INTERVAL_SECONDS = int(os.environ.get("ZHS_ASK_INTERVAL", _cfg.get("ask_interval_seconds", 10)))
FAST_TIMEOUT = 800
UI_TIMEOUT = 2500


class SubmissionLimitReached(RuntimeError):
    pass


def raise_for_platform_error(message: str):
    message = " ".join(message.split())
    if re.search(r"超过最大提交(数|数量|次数)|已达.*提交.*上限", message):
        raise SubmissionLimitReached(message)
    raise RuntimeError(f"平台拒绝发布：{message}")


def make_key(s: str) -> str:
    """基于问题全文生成去重 key，避免前几个词相同导致的误判"""
    s = re.sub(r'[^一-龥a-zA-Z0-9]', ' ', s)
    words = [w.lower() for w in s.split() if w]
    if not words:
        return s.strip()[:20]
    # 使用所有词做 key，避免短语级冲突
    return '/'.join(words)

def make_batch_questions(
    course: str,
    n: int,
    _retry: int = 0,
    _seen: set[str] | None = None,
) -> list[str]:
    if _seen is None:
        _seen = set()
    if _retry >= MAX_RETRY:
        print(f"⚠ 已达最大重试次数，仅生成 0 个问题")
        return []

    prompt = f"""
针对课程《{course}》，请一次性生成 {n} 个**新的**、**具体**、**不超过 30 字**的问题，每个问题以问号结尾。
问题之间用换行分隔，禁止出现序号或bullet。
"""
    for attempt in range(MAX_RETRY + 1):
        try:
            resp = client.chat.completions.create(
                model=MODEL,
                messages=[{"role": "user", "content": prompt}],
                temperature=0.9,
                max_tokens=45 * n
            ).choices[0].message.content.strip()
            break
        except Exception:
            if attempt < MAX_RETRY:
                print(f"  ⚠ API 调用失败，重试 {attempt + 1}/{MAX_RETRY}...")
                time.sleep(1)
            else:
                raise

    seen, out = set(), []
    for line in resp.splitlines():
        q = re.sub(r"^\s*(?:[-*•]|\d+[.、)])\s*", "", line).strip()
        if not q or len(q.rstrip("？?").strip()) < 4:
            continue
        if not q.endswith('？'):
            q = q.rstrip('?') + '？'
        key = make_key(q)
        if key and key not in seen and key not in _seen:
            seen.add(key)
            _seen.add(key)
            out.append(q)
            if len(out) == n:
                break
    if len(out) < n:
        out += make_batch_questions(course, n - len(out), _retry + 1, _seen)
    return out[:n]

def login(page):
    page.goto(
        "https://passport.zhihuishu.com/login?"
        "service=https%3A%2F%2Fonlineservice-api.zhihuishu.com%2Fgateway%2Ff%2Fv1%2Flogin%2Fgologin%3F"
        "fromurl%3Dhttps%253A%252F%252Fonlineweb.zhihuishu.com%252Fonlinestuh5",
        wait_until="domcontentloaded",
        timeout=60000,
    )
    input(">>> 扫码登录后进入我的学堂按回车 <<<")

def grab_courses(page):
    page.locator("dl dt").first.wait_for(state="attached", timeout=15000)
    cards = page.locator("dl dt")
    courses = []
    for i in range(cards.count()):
        try:
            name = cards.nth(i).locator(".courseName").first.text_content(timeout=UI_TIMEOUT).strip()
            qa_btn = cards.nth(i).locator('a:has-text("问答")')
            if qa_btn.count():
                courses.append((name, qa_btn))
        except Exception:
            continue
    print(f"共抓到 {len(courses)} 门课")
    return courses

def close_dialogs(page1):
    """尽量关闭引导弹窗，不直接删除页面 DOM。"""
    try:
        visible_dialog = page1.locator(".el-dialog__wrapper:visible").first
        if visible_dialog.is_visible(timeout=300):
            close_btn = visible_dialog.locator(".iconguanbi, .el-dialog__close").first
            if close_btn.count():
                close_btn.click(timeout=1000)
            else:
                page1.keyboard.press("Escape")
    except Exception:
        pass

def close_question_dialog(page1):
    dialog = page1.locator(".dialog-question:visible").first
    try:
        close_btn = dialog.locator(".iconguanbi, .el-dialog__close, .close").first
        if close_btn.count() and close_btn.is_visible():
            close_btn.click(timeout=1000)
        else:
            page1.keyboard.press("Escape")
        dialog.wait_for(state="hidden", timeout=1000)
    except Exception:
        pass

def ask_icon(page1):
    # 诊断 HTML 确认：点击事件挂在外层 div.ask-btn 上，svg 只是图标。
    return page1.locator('div.ask-btn[title="提问"]').first

def ensure_input_box(page1):
    """打开提问弹窗并返回输入框；失败时快速重试。"""
    textbox = page1.locator(
        '.dialog-question:visible textarea[placeholder="写下你的问题，以问号结尾"]'
    ).first
    for attempt in range(2):
        try:
            close_dialogs(page1)
            icon = ask_icon(page1)
            icon.wait_for(state="visible", timeout=UI_TIMEOUT)
            try:
                icon.click(timeout=UI_TIMEOUT)
            except Exception:
                box = icon.bounding_box()
                if not box:
                    raise
                page1.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)

            textbox.wait_for(state="visible", timeout=UI_TIMEOUT)
            return textbox
        except Exception as exc:
            if attempt:
                print(f"\n  调试：打开输入框失败：{exc}")
            page1.wait_for_timeout(200)

    try:
        DEBUG_DIR.mkdir(exist_ok=True)
        page1.screenshot(path=DEBUG_DIR / "input_box_failed.png", full_page=True)
        print(f"\n  调试：已保存失败截图 {DEBUG_DIR / 'input_box_failed.png'}")
    except Exception:
        pass
    return None

def click_publish(page1):
    """只点击当前可见弹窗里的发布按钮，避免命中隐藏的旧按钮。"""
    btn = page1.locator(
        ".dialog-question:visible .up-btn.set-btn:visible"
    ).first
    try:
        btn.wait_for(state="visible", timeout=UI_TIMEOUT)
        btn.click(timeout=UI_TIMEOUT)
        return
    except Exception as exc:
        last_error = exc

    DEBUG_DIR.mkdir(exist_ok=True)
    page1.screenshot(path=DEBUG_DIR / "publish_button_failed.png", full_page=True)
    raise RuntimeError(f"找不到可见的立即发布按钮，已保存截图：{DEBUG_DIR / 'publish_button_failed.png'}") from last_error

def wait_for_publish_result(page1) -> bool:
    """只在页面确认发布完成后返回 True。"""
    deadline = time.monotonic() + 3
    hidden_since = None
    dialog = page1.locator(".dialog-question:visible").first
    while time.monotonic() < deadline:
        try:
            if page1.locator("#captchaYidun:visible, .t-mask:visible").count():
                raise RuntimeError("检测到人机验证，发布未确认")
            error = page1.locator(".el-message--error:visible").first
            if error.count():
                raise_for_platform_error(error.inner_text(timeout=FAST_TIMEOUT))
            if page1.locator(".el-message--success:visible").count():
                return True
            if not dialog.count() or not dialog.is_visible():
                hidden_since = hidden_since or time.monotonic()
                if time.monotonic() - hidden_since >= 0.5:
                    return True
            else:
                hidden_since = None
        except RuntimeError:
            raise
        except Exception:
            pass
        page1.wait_for_timeout(100)
    return False

def auto_ask_course(page1, course: str, questions: list[str], dry_run: bool = False):
    """自动提交问题"""
    success_count = 0

    for i, q in enumerate(questions, 1):
        try:
            print(f"[{i}/{len(questions)}] 提问《{course}》：{q}  ", end="", flush=True)

            # 检查页面是否还可用
            try:
                page1.title()
            except Exception:
                print("❌ 页面已关闭，停止提问")
                return success_count

            # 确保输入框打开
            textbox = ensure_input_box(page1)
            if textbox is None:
                print("⚠ 无法打开输入框，跳过")
                continue

            # 填写问题
            textbox.fill(q)

            if dry_run:
                print("✔ dry-run 已填入，未发布")
                success_count += 1
                close_question_dialog(page1)
                continue

            # 点击当前可见弹窗里的发布按钮
            click_publish(page1)
            if not wait_for_publish_result(page1):
                raise RuntimeError("点击发布后未检测到成功状态，不计入成功")
            success_count += 1
            print("✔ 已提交")

            print(f"等待 {ASK_INTERVAL_SECONDS} 秒后继续...")
            time.sleep(ASK_INTERVAL_SECONDS)

        except SubmissionLimitReached:
            close_question_dialog(page1)
            raise
        except Exception as e:
            print(f"\n异常：{e}")
            print("⚠ 跳过当前问题，继续下一个")
            close_question_dialog(page1)

    return success_count

def run(playwright: Playwright, dry_run: bool = False):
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

        input(">>> 确认开始提问？按回车继续 <<<")

        for name, qa_btn in courses:
            print(f"\n===== 开始提问《{name}》 =====")
            while True:
                try:
                    n = int(input(f"请输入《{name}》要提问的次数（0 表示跳过）："))
                    if n < 0:
                        raise ValueError
                    break
                except ValueError:
                    print("请输入非负整数！")
            if n == 0:
                print("已跳过本课")
                continue

            if dry_run:
                qs = [f"测试问题{i}：如何理解本课程的核心内容？" for i in range(1, n + 1)]
            else:
                qs = make_batch_questions(name, n)
            print(f"已批量生成 {len(qs)} 个问题，准备依次提交。")

            with page.expect_popup(timeout=15000) as page1_info:
                qa_btn.click()
            page1 = page1_info.value

            # 只等待提问控件出现；页面持续有网络请求，等待 networkidle 会拖慢。
            page1.wait_for_load_state("domcontentloaded", timeout=30000)
            ask_icon(page1).wait_for(state="visible", timeout=15000)

            # 执行提问
            count = auto_ask_course(page1, name, qs, dry_run=dry_run)
            print(f"《{name}》完成 {count}/{len(qs)} 个问题")
            page1.close()

        print("\n全部课程提问完成！")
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
    parser.add_argument("--dry-run", action="store_true", help="只填入问题，不点击发布")
    args = parser.parse_args()
    with sync_playwright() as pw:
        run(pw, dry_run=args.dry_run)
