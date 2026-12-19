"""Run reviewed form inputs or serve the local workbench."""
import argparse
import asyncio
from pathlib import Path
import sys

def main():
    parser = argparse.ArgumentParser(prog='clauseguard')
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('init', help='首次创建当前目录的模型配置；保留已有配置')
    run = sub.add_parser('run', help='审查、修复并导出证据')
    run.add_argument('--bundle', type=Path, help='已审阅的输入包；省略时使用 MDN 表单')
    run.add_argument('--output', type=Path, default=Path('outputs/cli'))
    serve = sub.add_parser('serve', help='启动本地工作台')
    serve.add_argument('--port', type=int, default=8741)
    serve.add_argument('--output-root', type=Path, default=Path('outputs'))
    serve.add_argument('--bundle', type=Path, help='注册另一个已审阅输入包')
    args = parser.parse_args()
    if args.command == 'init':
        from .config import initialize_env
        try:
            created = initialize_env(Path.cwd() / '.env')
        except OSError as exc:
            parser.exit(1, '无法创建本地配置：' + str(exc) + '\n')
        print('已创建 .env，请填写模型密钥后启动。' if created else '已有 .env 路径，原有内容保持不变。')
        return
    if args.command == 'serve':
        import uvicorn
        from .server import create_app
        try:
            uvicorn.run(create_app(args.output_root, bundle_path=args.bundle),
                        host='127.0.0.1', port=args.port, log_level='warning')
        except (ValueError, OSError) as exc:
            parser.exit(1, '无法启动工作台：' + str(exc) + '\n')
        return
    from .agent import run_audit
    from .config import ModelSettings
    from .inputs import DEFAULT_BUNDLE, load_bundle
    settings = None
    def event(e):
        if e['status'] != 'running':
            print(f"[{e['status']}] {e['title']}", flush=True)
    try:
        settings = ModelSettings.from_env()
        bundle = load_bundle(args.bundle or DEFAULT_BUNDLE)
        report = asyncio.run(run_audit(args.output, bundle=bundle, on_event=event, settings=settings))
    except KeyboardInterrupt:
        print('任务已取消；已生成的证据保留在输出目录。', file=sys.stderr)
        raise SystemExit(130)
    except Exception as exc:
        message = f'{type(exc).__name__}: {exc}'
        print(settings.redact(message) if settings else message, file=sys.stderr)
        raise SystemExit(1)
    print(f"报告：{(args.output / 'report.html').resolve()}")
    print(f"发现 {report['summary']['findings']} / 已验证 {report['summary']['verified']}")
    if report.get('error'):
        print(report['error'], file=sys.stderr)
    if report.get('outcome') in {'failed', 'needs_review'}:
        raise SystemExit(1)

if __name__ == '__main__':
    main()
