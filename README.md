# 智慧树课堂问答自动化脚本

这个项目包含两个基于 Playwright 的智慧树问答辅助脚本：

- `fuckZHSq.py`：自动生成并发布课程提问。
- `fuckZHSa.py`：自动筛选非本人问题，调用 AI 生成回答并提交。

脚本使用 OpenAI 兼容接口，配置集中放在 `config.json`。

## 环境要求

- Python 3.11
- Playwright 浏览器环境
- 一个 OpenAI 兼容的本地或远程 API 服务

安装依赖：

```bash
python3 -m pip install -r requirements.txt
python3 -m playwright install
```


## 配置

编辑 `config.json`：

```json
{
    "api_key": "你的 API Key",
    "api_base": "你的 OpenAI 兼容接口地址",
    "model": "你的模型名",
    "ask_interval_seconds": 10,
    "answer_interval_seconds": 10
}
```

字段说明：

- `api_key`：API Key。
- `api_base`：OpenAI 兼容接口地址。
- `model`：使用的模型名。
- `ask_interval_seconds`：每次成功提问后的等待秒数。
- `answer_interval_seconds`：每次成功回答后的等待秒数。

也可以用环境变量临时覆盖：

```bash
ZHS_API_KEY=xxx ZHS_API_BASE=http://example.com/v1 ZHS_MODEL=xxx python fuckZHSq.py
```

提问和回答间隔可用：

```bash
ZHS_ASK_INTERVAL=15 python fuckZHSq.py
ZHS_ANSWER_INTERVAL=15 python fuckZHSa.py
```

## 自动提问

运行：

```bash
python3 fuckZHSq.py
```

流程：

1. 浏览器打开智慧树登录页。
2. 手动登录并进入“我的学堂”。
3. 回到终端按回车。
4. 脚本抓取课程。
5. 输入每门课要提问的次数。
6. 脚本调用 AI 批量生成问题并依次发布。

测试模式，不真正发布：

```bash
python3 fuckZHSq.py --dry-run
```

## 自动回答

运行：

```bash
python3 fuckZHSa.py
```

流程：

1. 浏览器打开智慧树登录页。
2. 手动登录并进入“我的学堂”。
3. 回到终端按回车。
4. 脚本打开课程问答页。
5. 自动识别本人昵称。
6. 跳过本人提出的问题。
7. 检查问题是否可回答。
8. 可回答时才调用 AI，生成答案并提交。

测试模式，不真正发布：

```bash
python3 fuckZHSa.py --dry-run
```

## 本人昵称识别

`fuckZHSa.py` 自动识别本人昵称。

识别顺序：

1. 打开智慧树账号管理页：
   `https://user.zhihuishu.com/zhsuser/account/new`
2. 从账号页、网页状态和缓存中抓取候选姓名。
3. 与问答列表作者或“我的提问”作者做匹配。
4. 如果无法确认本人昵称，脚本会停止，避免回答自己的问题。

## 提交上限与异常处理

如果平台返回类似：

```text
超过最大提交数
```

脚本会立即停止，不会继续循环提交。

发布成功不是只看按钮点击，而是会检查页面成功状态、弹窗关闭、人机验证和错误提示。

调试截图会保存到：

```text
debug_output/
```

## 常见问题

###  ModuleNotFoundError: No module named 'openai'

说明当前 Python 环境没装依赖。执行：

```bash
python3 -m pip install -r requirements.txt
```

### Playwright 提示浏览器不存在

执行：

```bash
python3 -m playwright install
```

### API 连接失败

确认 `config.json` 里的 `api_base` 正在运行，例如：

```bash
curl http://你的接口地址/v1/models
```

### 脚本识别不到课程

确认你已经登录并进入“我的学堂”，然后再回到终端按回车。

### 自动回答一直跳过

常见原因：

- 当前问题不可回答，页面没有“我来回答”按钮。
- 问题是本人提出的。
- 平台达到提交上限。
- 页面结构变化，需要重新抓截图调试。

## 文件说明

```text
config.json        API 和间隔配置
requirements.txt   Python 依赖
fuckZHSq.py        自动提问脚本
fuckZHSa.py        自动回答脚本
README.md          使用说明
```

## 注意

脚本会自动操作网页，请控制提交频率。`ask_interval_seconds` 和 `answer_interval_seconds` 不建议设置过低。
