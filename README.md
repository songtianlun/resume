# Resume

[![Build Resume](https://github.com/songtianlun/resume/actions/workflows/build.yml/badge.svg)](https://github.com/songtianlun/resume/actions/workflows/build.yml)

使用 LaTeX (XeLaTeX) 编写并通过 GitHub Actions 自动构建发布的个人简历。

## 📥 下载最新版本

- **直接下载 PDF**：[resume.pdf](https://github.com/songtianlun/resume/releases/latest/download/resume.pdf)

## 📁 目录结构

```text
.
├── .github/
│   └── workflows/
│       └── build.yml           # GitHub Actions 自动编译与发布工作流
├── src/                        # LaTeX 源码与模板资源（独立可编译目录）
│   ├── resume.tex              # 简历正文源码
│   ├── resume.cls              # 简历样式类定义
│   ├── fontawesome.sty         # FontAwesome 图标宏包
│   ├── linespacing_fix.sty     # 行距修正宏包
│   ├── zh_CN-Adobefonts_*.sty  # 中文字体配置
│   ├── fonts/                  # 内置中英文字体及图标字体
│   └── images/                 # 图片资源
├── scripts/
│   └── dev.py                  # 本地实时监听与浏览器热重载预览服务
├── Makefile                    # 本地 / Docker 一键构建与热预览脚本
├── .gitignore
└── README.md
```

## 🛠️ 本地开发与构建

### 实时编辑预览（类 Overleaf 双栏热重载）

运行以下命令启动本地双栏编辑与实时预览服务（自动检测本机 TeX Live 或 Docker，无需额外依赖）：

```bash
make dev
```

启动后在浏览器打开 `http://127.0.0.1:8080`：
- **左侧编辑 + 右侧实时预览**：可直接在浏览器左侧编辑 `src/resume.tex`（也支持切换编辑 `resume.cls` / `.sty`），支持 `Ctrl+S` 保存、自动保存（停止输入 1.2s 自动保存并编译）、可拖拽分栏比例与 `Split / Editor / Preview` 视图切换。
- **双向同步**：同样兼容你用外部编辑器（VS Code / Cursor / Vim）直接修改 `src/` 文件，保存后会自动编译并同步刷新预览与编辑器内容。
- **错误提示**：编译出错时在右侧底部直接展示 LaTeX 错误日志（启用字体缓存后增量重编译约 2 秒）。
- 如需自定义端口或强制指定编译引擎：
  ```bash
  make dev PORT=8888 ENGINE=docker   # ENGINE 支持 auto / docker / local
  ```

### 单次构建

#### 方式一：Docker 构建（推荐，无需本地安装 TeX Live）

使用与 CI 完全一致的 TeX Live 镜像编译：

```bash
make docker
```

#### 方式二：本地 TeX Live 构建

需要本地已安装 `latexmk` 与 `xelatex`：

```bash
make
```

编译产物会输出到 `dist/resume.pdf`。清理临时文件可执行：

```bash
make clean
```

## ⚙️ CI/CD 工作流

- **推送到 `main` 分支 / 手动触发**：自动使用 XeLaTeX 编译 `src/resume.tex`，并直接覆盖更新 `latest` Release 中的 `resume.pdf`。
- **提交 Pull Request**：自动执行编译校验并上传预览 Artifact，不修改 Release。

## 📄 模板来源

本简历使用的 LaTeX 模板源自以下开源项目：

- **Overleaf 在线模板**：[Chinese Resume Template（中文简历模板）](https://www.overleaf.com/latex/templates/chinese-resume-template-zhong-wen-jian-li-mo-ban/fbdypsjmgwbb)
- **对应 GitHub 仓库**：[changren-wcr/Chinese-Resume-Template](https://github.com/changren-wcr/Chinese-Resume-Template)（支持右上角照片与详细中文注释）
- **底层模板类**：基于 [billryan/resume](https://github.com/billryan/resume)（`resume.cls`、`linespacing_fix.sty` 及中文字体配置，MIT License）衍生修改

