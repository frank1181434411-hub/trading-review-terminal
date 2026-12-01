# MOD 开发

拷贝 mods/example_mod 到一个新目录，为 manifest 设置唯一 ID、名称、作者、说明、版本、入口、API 版本、最低程序版本、依赖和权限。入口定义 `register(api)`。建立 QWidget 页面用 `api.register_page("页面名", factory)`，factory 返回新页面，界面在主线程创建。统计指标用 `api.register_metric("指标名", callback)`，回调接收当前过滤后的已关闭主单序列。

把目录放到工作区的 mods，在界面重新扫描，授权后重启。状态页可以查看格式错误、ID 冲突、版本问题、依赖和初始化错误。修改 manifest 或入口后需要重新授权。使用 --safe-mode 启动可忽略已授权 MOD。

Python 代码拥有当前应用进程的权限。插件声明用于宿主 API 授权与说明，操作系统隔离由运行环境决定。扩展自己保存的数据使用 api.get / api.set。除示例使用的模块外，EXE 对新增的 Python 第三方包可能需要重新打包。
