# 批量地址转经纬度网页

这个目录已经改成“后端代理版”。

每个用户都在页面里输入自己的高德 Key 或百度 AK，后端只负责代理转发，不把你的密钥写死在代码里。

## 文件说明

- `index.html`：高德页面
- `baidu.html`：百度页面
- `app.js`：高德页面脚本
- `baidu.js`：百度页面脚本
- `styles.css`：样式文件
- `server.py`：本地代理服务
- `.env.example`：可选的服务端默认密钥示例

## 使用方式

默认推荐模式：

1. 启动 `server.py`
2. 打开网页
3. 每个用户在页面里输入自己的高德 Key 或百度 AK
4. 页面通过你的代理服务转发请求

## 可选配置

如果你确实想给自己保留一个默认密钥，也可以把 `geocoder/.env.example` 复制成 `geocoder/.env` 后填写：

```env
AMAP_KEY=你的高德Key
BAIDU_AK=你的百度AK
GEOCODER_HOST=127.0.0.1
GEOCODER_PORT=8000
```

不填也可以正常运行，只要页面里手动输入密钥即可。

## 启动方式

在项目根目录运行：

```powershell
python geocoder/server.py
```

启动后访问：

```text
http://127.0.0.1:8000/index.html
http://127.0.0.1:8000/baidu.html
```

## 当前能力

- 高德批量地理编码
- 百度批量地理编码
- 批量地址输入，一行一个
- 失败地址提取
- 仅重跑失败地址
- Excel 导出
- 不把你的密钥写死在前端或仓库里

## 发布建议

如果你要正式发布到公网，建议一起部署：

1. 这个 `geocoder` 目录下的静态页面
2. `server.py` 代理服务
3. 服务端的 `.env` 密钥配置

这样用户访问的是你的网页，但真正请求第三方地图接口的是你的服务器。

## Railway 部署

这个项目已经补好了 Railway 部署文件：

- [railway.json](/d:/多目标优化/codex/railway.json)
- [nixpacks.toml](/d:/多目标优化/codex/nixpacks.toml)

部署时可以直接把整个项目推到 GitHub，再在 Railway 里选择该仓库。

Railway 会按下面的方式启动：

```text
python geocoder/server.py
```

上线后建议在 Railway 里配置这些环境变量：

```env
GEOCODER_HOST=0.0.0.0
PORT=8000
```

如果你想给自己保留默认密钥，也可以额外配置：

```env
AMAP_KEY=你的高德Key
BAIDU_AK=你的百度AK
```

但如果你希望每个用户都输入自己的 Key/AK，这两个变量可以不填。
