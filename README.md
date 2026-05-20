# Web Task Annotation UI

这是一个可独立拷贝的标注包。标注人员不需要手写 JSON，直接启动本地服务后在网页里填写。

## 启动

```bash
python3 server.py --host 127.0.0.1 --port 8782
```

如果需要从另一台机器访问，启动时使用：

```bash
python3 server.py --host 0.0.0.0 --port 8782
```

然后打开：

```text
http://127.0.0.1:8782
```

或用服务器 IP：

```text
http://<server-ip>:8782
```

## 路径

所有默认路径都是相对当前包目录的路径，不依赖 `/data/czj`：

- 任务文件：`tasks/tasks.jsonl`
- 标注输出：`annotations/annotations.json`
- JSONL 输出：`annotations/annotations.jsonl`
- 标注说明（完整版）：`docs/ANNOTATION_INSTRUCTIONS.md`
- 标注速查（外包版）：`docs/ANNOTATION_QUICK_GUIDE.md`

## 功能

- 支持按数据集、状态、关键词筛选任务。
- 支持输入 `task_id` 直接跳转。
- 支持实时保存，切换任务前会自动 flush 当前修改。
- 支持 Type 1/2/3/4 和 UA 标注。
- 支持纯操作题只标 Type 4。
- 支持任务过时后的改写：改写任务、目标网址、domain 和改写原因会保存到 `task_revision` 字段。

