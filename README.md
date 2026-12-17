# 1K拼豆图纸实验室

把任意图片转成可施工的拼豆图纸：真实厂商色号、限定用色数、可打印带坐标的图纸。
本工程是技术验证工程，目标是**用量化指标回答「哪套技术效果最好」**。

- **官网**：https://pd.bestu.top/ （在线使用）
- **项目介绍站**：https://860016.github.io/pindou-site/ （拼豆入门指南与在线试拼）

## 快速开始

```bash
pip install -r requirements.txt
python -m uvicorn app.main:app --host 127.0.0.1 --port 8848
```

浏览器打开 http://127.0.0.1:8848 。

依赖：`numpy`、`pillow`、`fastapi`、`uvicorn`，以及可选的 `opencv-python`。

## 核心能力

- 真实厂商色卡：MARD / Hama / Perler / Artkal
- 子色板限色、CIEDE2000 色差、MRF / ICM 全局优化
- 写实照片卡通化、图形 / Logo 专用流水线
- 熨烫效果模拟、混色与抖动、可拼性指标
- 预览图、SVG / PDF / CSV 图纸与物料清单
- 图纸反向识别、逐格编辑与会话保存

## 目录

```
app/
  main.py            FastAPI 路由
  core/              颜色、色板、流水线、渲染、导出等核心模块
  static/            单文件前端与示例图
data/palettes/       真实色卡 CSV
cloudfunctions/      可选 AI 代理云函数
pindou-miniprogram/  微信小程序端
bench*.py            消融实验脚本
```

## 运行实验

```bash
python bench.py
```

结果写入 `out/`（该目录默认不纳入版本库）。

## 许可证

MIT License，详见 [LICENSE](LICENSE)。
