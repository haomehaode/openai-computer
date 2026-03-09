"""
GPT-5.4 控制电脑示例 - Computer Use

基于 OpenAI Responses API 的 computer 工具，通过大模型控制浏览器。
模型会查看屏幕截图，返回点击、输入、滚动等操作，本脚本执行这些操作。

参考文档: https://developers.openai.com/api/docs/guides/tools-computer-use
"""

import base64
import os
import sys
import time

from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()
from playwright.sync_api import sync_playwright


# ============ 配置 ============
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
OPENAI_BASE_URL = os.getenv("OPENAI_BASE_URL", "https://api.360.cn/v1")
MODEL = os.getenv("OPENAI_MODEL", "gpt-5.4")
MAX_TURNS = 24  # 最大交互轮数
INTER_ACTION_DELAY_MS = 120  # 操作之间的延迟（毫秒）
BROWSER_DATA_DIR = os.getenv("BROWSER_DATA_DIR", "./browser_data")  # 持久化目录，保存登录态


def capture_screenshot(page) -> str:
    """截取页面截图，返回 base64 编码的 data URL"""
    screenshot_bytes = page.screenshot(type="png")
    b64 = base64.b64encode(screenshot_bytes).decode("utf-8")
    return f"data:image/png;base64,{b64}"


def normalize_key(key: str) -> str:
    """将模型返回的按键名转换为 Playwright 格式"""
    lookup = key.strip().upper()
    key_map = {
        "CTRL": "Control", "CONTROL": "Control",
        "CMD": "Meta", "COMMAND": "Meta", "META": "Meta",
        "ALT": "Alt", "OPTION": "Alt",
        "SHIFT": "Shift",
        "ENTER": "Enter", "RETURN": "Enter",
        "ESC": "Escape", "ESCAPE": "Escape",
        "SPACE": "Space", "TAB": "Tab",
        "BACKSPACE": "Backspace", "DELETE": "Delete",
        "HOME": "Home", "END": "End",
        "PGUP": "PageUp", "PAGEUP": "PageUp",
        "PGDN": "PageDown", "PAGEDOWN": "PageDown",
        "UP": "ArrowUp", "ARROWUP": "ArrowUp",
        "DOWN": "ArrowDown", "ARROWDOWN": "ArrowDown",
        "LEFT": "ArrowLeft", "ARROWLEFT": "ArrowLeft",
        "RIGHT": "ArrowRight", "ARROWRIGHT": "ArrowRight",
    }
    return key_map.get(lookup, key if len(key) == 1 else key.capitalize())


def _to_dict(obj):
    """将 API 返回的对象转为字典"""
    if isinstance(obj, dict):
        return obj
    if hasattr(obj, "model_dump"):
        return obj.model_dump()
    if hasattr(obj, "dict"):
        return obj.dict()
    return dict(vars(obj)) if hasattr(obj, "__dict__") else {}


def execute_action(page, action):
    """执行单个 computer 操作"""
    action = _to_dict(action)
    action_type = action.get("type", "")
    x = float(action.get("x", 0))
    y = float(action.get("y", 0))
    button_val = action.get("button")
    button = "right" if button_val in ("right", 2, 3) else "middle" if button_val in ("middle", "wheel") else "left"

    match action_type:
        case "click":
            page.mouse.click(x, y, button=button)
        case "double_click":
            page.mouse.dblclick(x, y, button=button)
        case "move":
            page.mouse.move(x, y)
        case "drag":
            path = action.get("path", [])
            if len(path) < 2:
                raise ValueError("drag 操作需要至少 2 个路径点")
            start = path[0]
            page.mouse.move(start.get("x", 0), start.get("y", 0))
            page.mouse.down()
            for pt in path[1:]:
                page.mouse.move(pt.get("x", 0), pt.get("y", 0))
            page.mouse.up()
        case "scroll":
            if x and y:
                page.mouse.move(x, y)
            delta_x = action.get("delta_x") or action.get("deltaX") or 0
            delta_y = action.get("delta_y") or action.get("deltaY") or action.get("scroll_y") or 0
            page.mouse.wheel(delta_x, delta_y)
        case "type":
            text = str(action.get("text", ""))
            page.keyboard.type(text)
        case "keypress":
            keys_raw = action.get("keys") or [action.get("key", "")]
            keys = [normalize_key(str(k)) for k in keys_raw if k]
            if keys:
                page.keyboard.press("+".join(keys))
        case "wait":
            ms = action.get("ms") or action.get("duration_ms") or 1000
            time.sleep(max(0, ms / 1000))
        case "screenshot":
            pass  # 截图在循环中统一处理
        case _:
            raise ValueError(f"未知操作类型: {action_type}")

    if action_type not in ("wait", "screenshot"):
        time.sleep(INTER_ACTION_DELAY_MS / 1000)


def extract_computer_calls(response) -> list:
    """从 API 响应中提取 computer_call 项"""
    output = getattr(response, "output", None) or []
    return [item for item in output if getattr(item, "type", None) == "computer_call"]


def _get_actions(call) -> list:
    """从 computer_call 中提取 actions 列表"""
    actions = getattr(call, "actions", None) or []
    return [a if isinstance(a, dict) else _to_dict(a) for a in actions]


def extract_message_text(response) -> str:
    """从 API 响应中提取助手消息文本"""
    output = getattr(response, "output", None) or []
    texts = []
    for item in output:
        if getattr(item, "type", None) == "message":
            content = getattr(item, "content", None) or []
            for part in content:
                if getattr(part, "type", None) == "output_text":
                    t = getattr(part, "text", None)
                    if t:
                        texts.append(t.strip())
    return "\n\n".join(texts)


def run_computer_loop(
    client: OpenAI,
    page,
    task: str,
    start_url: str = "about:blank",
    headless: bool = True,
):
    """
    运行 Computer Use 主循环：
    1. 打开页面并截屏
    2. 将任务和截图发给模型
    3. 模型返回操作（点击、输入等）
    4. 执行操作，截新图，重复直到任务完成
    """
    page.goto(start_url, wait_until="load")
    page.set_viewport_size({"width": 1440, "height": 900})

    instructions = """你是一个电脑操作助手。用户会给你任务，你需要通过 computer 工具来操作浏览器界面完成任务。
你可以执行：点击、双击、拖拽、输入文字、按键、滚动、等待、截图等操作。
请根据当前屏幕内容，一步步完成用户的任务。完成后用自然语言总结你做了什么。"""

    previous_response_id = None
    next_input = [
        {
            "role": "user",
            "content": [
                {"type": "input_text", "text": task},
                {"type": "input_image", "image_url": capture_screenshot(page), "detail": "original"},
            ],
        }
    ]

    for turn in range(1, MAX_TURNS + 1):
        print(f"\n--- 第 {turn} 轮 ---")

        response = client.responses.create(
            model=MODEL,
            instructions=instructions,
            input=next_input,
            tools=[{"type": "computer"}],
            previous_response_id=previous_response_id,
            truncation="auto",
        )

        previous_response_id = response.id

        # 检查是否有 computer_call
        computer_calls = extract_computer_calls(response)
        if not computer_calls:
            final_text = extract_message_text(response)
            if final_text:
                print(f"\n任务完成:\n{final_text}")
                return final_text
            break

        # 执行所有 computer_call 中的操作
        tool_outputs = []
        for call in computer_calls:
            actions = _get_actions(call)
            call_id = getattr(call, "call_id", None)

            # 安全检查（示例中简化处理）
            pending = getattr(call, "pending_safety_checks", None) or []
            if pending:
                print("⚠ 模型请求了需要人工确认的操作，当前示例不支持，已停止")
                return None

            for action in actions:
                act_type = action.get("type", "")
                print(f"  执行: {act_type}")
                try:
                    execute_action(page, action)
                except Exception as e:
                    print(f"  执行失败: {e}")

            # 截取新图作为 tool output
            screenshot_url = capture_screenshot(page)
            tool_outputs.append({
                "type": "computer_call_output",
                "call_id": call_id,
                "output": {"type": "computer_screenshot", "image_url": screenshot_url},
            })

        next_input = tool_outputs

    print("\n达到最大轮数，任务未完成")
    return None


def main():
    if not OPENAI_API_KEY:
        print("请设置环境变量 OPENAI_API_KEY")
        print("示例: set OPENAI_API_KEY=sk-xxx  (Windows) 或 export OPENAI_API_KEY=sk-xxx  (Linux/Mac)")
        return

    client = OpenAI(api_key=OPENAI_API_KEY, base_url=OPENAI_BASE_URL)

    # 支持命令行参数
    if len(sys.argv) > 1:
        task = " ".join(sys.argv[1:])
        start_url = "https://www.baidu.com"  # 默认起始页
    else:
        #task = "请在百度搜索框输入 'OpenAI' 并搜索，然后告诉我搜索结果的第一条标题并写入腾讯文档中"
        task = "帮我在京东网站搜索适合女生日常拍照的，预算在7000元以下的手机，并加入购物车"
        start_url = "https://www.jd.com"
        print("用法: python computer_control.py <你的任务>")
        print("示例: python computer_control.py 在百度搜索 OpenAI")
        print(f"\n默认任务: {task}\n")

    print("启动浏览器（持久化登录态）...")
    with sync_playwright() as p:
        # launch_persistent_context 会保存 cookies、localStorage 等到 BROWSER_DATA_DIR
        context = p.chromium.launch_persistent_context(
            user_data_dir=BROWSER_DATA_DIR,
            channel="msedge",
            headless=False,
            viewport={"width": 1440, "height": 900},
        )
        page = context.pages[0] if context.pages else context.new_page()

        try:
            run_computer_loop(client, page, task, start_url=start_url, headless=False)
        finally:
            context.close()


if __name__ == "__main__":
    main()
