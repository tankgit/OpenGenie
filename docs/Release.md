# 维护者发布说明

## 静态主页

[项目主页](https://tankgit.github.io/OpenGenie/) 从 `gh-pages` 分支根目录发布。该分支只包含 `site/index.html`、`site/assets/` 的内容和空的 `.nojekyll`。GitHub Pages 的发布来源选择 **Deploy from a branch → gh-pages → / (root)**。网站使用相对路径，可在 `/OpenGenie/` 子路径下运行。

发布更新时，从核对过的版本导出静态文件，解压到单独检出的 `gh-pages` 工作区，检查变更后提交。不要把源码、测试文件或本地配置放入站点分支。

```sh
git archive --format=zip -o OpenGenie-site.zip HEAD:site assets index.html
```

主页和 App 读取 `tankgit/OpenGenie` 的最新正式 Release。主页遇到网络故障或 GitHub API 限流时会显示上次核实过的版本。发布新版本后，核对 GitHub 返回的文件大小、发布时间和 SHA-256，再更新 `site/assets/js/site.js` 的 `published` 及 `site/index.html` 的脚本版本参数。没有正式版或返回 404 时主页提供源码入口。请使用 `vX.Y.Z` 标签，上传同版本的 `OpenGenie-X.Y.Z.dmg`。App 只接受这个仓库的安装包，要求 GitHub 返回 SHA-256 摘要，安装前检查签名。不同开发团队的正式版本无法原地自动更新。

## 本地验证

安装 Swift 编译工具、`uv`、`jq` 和 Python 3.12。`PYTHON_DIST` 可指定 uv 管理的原生 arm64 CPython 3.12 目录。打包会把 Python 和依赖一同写入应用。

```sh
uv python install 3.12
export PYTHON_DIST="$(dirname "$(dirname "$(uv python find --managed-python 3.12)")")"
OPENGENIE_LOCAL_TEST=1 scripts/package.sh
OPENGENIE_TEST_APP="$PWD/build/public/local/OpenGenie.app" core/.venv/bin/python core/tests/core_lifecycle_test.py AppLifecycle.test_cua_off_and_back
```

`-local-only.dmg` 仅供本机验证，不要作为 Release 分发。发布前检查安装包不含 `.env`、用户配置、调试记录、证书、私钥和额外录音。

## 个人签名和公证

用个人 Apple Developer 团队签发的 Developer ID Application 证书及配套私钥。可用 `security find-identity -v -p codesigning` 核对本机身份。用 `xcrun notarytool store-credentials` 在钥匙串建立同一团队的独立公证配置。私钥和口令留在钥匙串，不进仓库。

```sh
export OPENGENIE_PERSONAL_TEAM_ID='<个人 Team ID>'
export OPENGENIE_NOTARY_PROFILE='<个人公证配置名>'
VERSION=1.0.0 BUILD_NUMBER=28 scripts/package.sh
```

打包脚本要求恰好一个匹配团队的有效身份。它签署内置运行环境和应用，验证空配置导入，再分别对 App、DMG 公证并装订。上传前核对版本、签名、Gatekeeper、下载校验值及目标仓库。若同版本已发布，请递增版本号，勿覆盖历史资产。
