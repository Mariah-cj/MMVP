# Singsing · 日系治愈手绘翻唱 MV 创作工具

面向个人电脑（RTX 4060 8G 显存）打造的翻唱短视频创作工具：将你的温暖人声自拍视频，转化为「日系治愈手绘故事 + 暖光漫画框虚拟歌手 + 呼吸感动态歌词」的专属流派 MV。

## 快速开始（Level 1）

```powershell
# 1. 创建演示工程（包含程序生成的日系水彩风占位图、手绘拍立得框、测试人声/和弦）
uv run singsing init-demo

# 2. 渲染第一条 10 秒 9:16 竖屏样片
uv run singsing render projects/demo_l1
```

渲染完成后，打开 `projects/demo_l1/output/preview.mp4` 即可查看效果。
