# Qwen Image 2.1 · 图像工坊

给 ComfyUI 里的 Qwen Image 2.1 封装的轻量 WebUI：文生图和图像编辑在同一个暗房工作台完成——参考图为空即文生图，放 1–10 张参考图即图像编辑。详阅 `README.md`。

## 开发约定
- 仅使用 Python 标准库与原生前端，零第三方依赖；本地调试运行 `python3 run.py`。
- 工作流节点图定义在 `workflow.py`，对接 ComfyUI 官方模板 `image_qwen_image_2_1_t2i` / `image_qwen_image_2_1_image_edit`。
- 运行时状态保存在 `config.json`，默认值定义在 `server.py` 的 `DEFAULT_CONFIG`。
- 生成结果存放在 `outputs/`，缩略图缓存在 `thumbs/`，参考图上传存放在 `uploads/`，均不纳入 Git 版本控制。
