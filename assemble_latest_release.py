"""Assemble fresh client, full server, analysis and current configuration bundles."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import zipfile

from app_update import APP_VERSION, MAIN_EXECUTABLE, MANAGER_EXECUTABLE, installed_version, client_executable
from config_data_sync import DATASETS, load_baseline, plan_updates, public_bundle, read_local, validate_bundle
from preset_sync import validate_presets
from release_config import validate_release_config
from update_repository import UpdateRepository


ROOT = Path(__file__).resolve().parent


def read_json(path):
    return Path(path).read_text(encoding='utf-8-sig')


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def file_hash(path):
    value = hashlib.sha256()
    with Path(path).open('rb') as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b''):
            value.update(chunk)
    return value.hexdigest()


def checked_output(name):
    if not re.fullmatch(r'[A-Za-z0-9_.-]+', name):
        raise ValueError('Invalid release name')
    path = (ROOT / 'dist' / name).resolve()
    if not path.is_relative_to((ROOT / 'dist').resolve()):
        raise ValueError('Output must be inside workspace dist')
    return path


def archive(folder, target, prefix):
    if target.exists() or Path(str(target) + '.sha256').exists():
        raise ValueError(f'Archive already exists: {target.name}')
    files = sorted(path for path in folder.rglob('*') if path.is_file())
    with zipfile.ZipFile(target, 'x', zipfile.ZIP_DEFLATED, compresslevel=6) as bundle:
        for path in files:
            # Version archives are already compressed and can be large.
            compression = zipfile.ZIP_STORED if path.suffix.lower() == '.zip' else zipfile.ZIP_DEFLATED
            bundle.write(path, prefix + '/' + path.relative_to(folder).as_posix(), compress_type=compression)
    with zipfile.ZipFile(target) as bundle:
        if bundle.testzip() is not None or len(bundle.namelist()) != len(set(bundle.namelist())):
            raise ValueError(f'Invalid ZIP: {target.name}')
    digest = file_hash(target)
    Path(str(target) + '.sha256').write_text(f'{digest}  {target.name}\n', encoding='ascii')
    print(f'Verified archive: {target.name} ({target.stat().st_size:,} bytes)', flush=True)
    return dict(file=target.name, size=target.stat().st_size, sha256=digest, entries=len(files))


def assemble(name, release_date):
    release = checked_output(name)
    client, server, analysis = (checked_output(name + suffix) for suffix in ('_client', '_server', '_analysis'))
    if checked_output('V' + APP_VERSION).exists():
        client = checked_output('V' + APP_VERSION)
    if release.exists():
        raise ValueError('Use a fresh full-release directory')
    for suffix in ('_client', '_server', '_server_patch', '_analysis', '_full'):
        if (ROOT / 'dist' / (name + suffix + '.zip')).exists():
            raise ValueError('One of the target archives already exists')
    if (ROOT / 'dist' / ('V' + APP_VERSION + '.zip')).exists():
        raise ValueError('The client version ZIP already exists; use a new version')
    for directory, executable in ((client, client_executable(client).name if client_executable(client) else MAIN_EXECUTABLE), (server, 'liming_battle_records_server.exe'),
                                  (analysis, 'liming_battle_analysis.exe')):
        if not (directory / executable).is_file():
            raise ValueError(f'Missing executable: {directory.name}/{executable}')
    if installed_version(client) != APP_VERSION:
        raise ValueError('Client version differs from current source')
    validation = validate_release_config(client)
    bundle = validate_bundle(public_bundle(client))
    server_bundle = validate_bundle(json.loads(read_json(server / 'config_data.json')))
    if bundle != server_bundle:
        raise ValueError('Client and server page data must match')
    local = read_local(client)
    baseline = load_baseline(client, 'https://release-check.invalid/api/config-data')
    _, _, counts = plan_updates(local, bundle['datasets'], baseline, list(DATASETS), 'incremental')
    if any(row['kept'] or row['added'] or row['updated'] for row in counts.values()):
        raise ValueError('Fresh release baseline does not match the public data')
    teams = validate_presets(json.loads(read_json(client / 'config/team_presets.json')))
    write_json(server / 'team_presets.json', {'schemaVersion': 1, 'preset_teams': teams})
    shutil.copy2(client / 'config/battle_quests.json', server / 'battle_quests.json')
    deployment = (
        f'黎明界迷宫助手 V{APP_VERSION} 完整服务端（{release_date}）\n\n'
        '首次部署：完整解压 server 目录，运行 start_server.bat。默认端口15565。\n'
        '包含通关记录、队伍同步、页面数据下载、客户端更新与历史版本存档。\n'
        '升级已有服务器：先停止服务，备份并保留原 data、team_presets.json、config_data.json\n'
        '、updates、client_versions 和 server_settings.json，再替换程序；按需使用本包公开数据。\n'
        '已有同号版本存档不应被覆盖。具体发布与启动参数见 README.md。\n'
        '各版本完整客户端 ZIP 或文件夹放进 EXE 旁的 client_versions，会在后台自动识别。\n'
        '目录名可在 server_settings.json 的 versions_dir 中修改，修改后重启。\n'
        'source 目录附带对应服务端源码；本包不包含原服务器数据库。\n')
    (server / '部署说明.txt').write_text(deployment, encoding='utf-8-sig')
    notes = f'V{APP_VERSION}：统一文档数据目录、一次性迁移、隐藏启动、关闭双击启动、服务端版本更新日志'
    client_notes = (
        f'黎明界迷宫助手 V{APP_VERSION} 客户端（{release_date}）\n\n'
        '完整解压后双击多开账户管理.exe。请保留 _internal 和所有配套资源。\n'
        '顶部“多账号管理”记住本地账号与ADB，可选设备或手动输入地址，新建或选择后显示内容。\n'
        '左侧直接使用本地账号名称；选择账号后显示对应助手的当前操作与最近日志。\n'
        '“账号配置”标签可修改设备和绑定账号，修改后须先点击“保存配置”才能启动。\n'
        '启动不会自动保存配置，运行中的助手在下次启动时应用新绑定。\n'
        '第26页“页面数据”支持第1/2/3/4/5/7/22/24页增量更新或替换，应用前自动备份。\n'
        '页面数据接口需部署对应服务端。多账号说明见 MULTI_ACCOUNT_README.md。\n'
        '单击或双击左侧账号只选择配置；点击启动当前或启动全部时默认隐藏助手。\n'
        '升级前退出旧助手。配置、进度和加密账号统一保存到 Windows 文档中的 LmjAutoManage。\n'
        '首次启动自动补齐历史数据，每个旧目录只迁移一次；已有新数据不覆盖，原文件保留备份。\n'
        '游戏账号仍绑定原Windows用户，发布包不携带账号或本次对局缓存。\n')
    (client / '使用说明.txt').write_text(client_notes, encoding='utf-8-sig')
    # A small upgrade package lets existing deployments retain their own history and data.
    patch_source = ROOT / 'build' / (name + '_server_patch_staging')
    if patch_source.exists():
        raise ValueError('Server patch staging already exists')
    patch_source.mkdir(parents=True)
    for entry in server.iterdir():
        destination = patch_source / entry.name
        if entry.is_dir():
            if entry.name in ('source', 'client_versions'):
                shutil.copytree(entry, destination)
        elif entry.name in ('liming_battle_records_server.exe', 'start_server.bat', 'README.md',
                            'server_settings.json', 'priwiki_character_names.json'):
            shutil.copy2(entry, destination)
    (patch_source / '升级说明.txt').write_text(
        f'V{APP_VERSION} 服务端升级补丁\n\n'
        '先停止服务，替换EXE、启动脚本和说明文件后重新启动。\n'
        'server_settings.json 仅在旧目录没有该文件时添加；已有自定义设置请保留。\n'
        '保留原 data、updates、client_versions 及所有已发布的页面和队伍数据。\n'
        '把各版本完整客户端ZIP或文件夹放入client_versions，服务端会后台自动识别。\n'
        '本补丁不附带历史版本或页面数据，首次部署请使用完整服务端包。\n', encoding='utf-8-sig')
    repository_path = server / 'updates'
    if repository_path.exists():
        raise ValueError('Server updates staging already exists; use a fresh build')
    original = ROOT / 'dist/liming_maze_assistant_V4.41_20261111_server/updates'
    if not original.exists():
        original = ROOT / 'dist/liming_maze_assistant_V4.40_20261111_server/updates'
    if not original.exists():
        original = ROOT / 'server/updates'
    if original.exists():
        shutil.copytree(original, repository_path, ignore=shutil.ignore_patterns('.work', '.publishing-*', '*.tmp'))
    repository = UpdateRepository(repository_path)
    known = {row['version'] for row in repository.versions()}
    for path in (ROOT / 'dist/liming_maze_assistant_V4.38_20261109_final',
                 ROOT / 'dist/liming_maze_assistant_V4.39_20261109',
                 ROOT / 'dist/liming_maze_assistant_V4.40_20261111_client',
                 ROOT / 'dist/liming_maze_assistant_V4.41_20261111_client',
                 ROOT / 'dist/liming_maze_assistant_V4.41.1_20261111_client'):
        if not (path / 'client_version.json').is_file():
            continue
        version = installed_version(path)
        if version not in known:
            print(f'Archiving upgrade base V{version}…', flush=True)
            repository.publish(path, notes=f'保留的 V{version} 升级与回退基准', activate=False, warm_cache=False)
            known.add(version)
    if APP_VERSION in known:
        raise ValueError('This version is already archived in the staging repository')
    print(f'Publishing local update archive V{APP_VERSION}…', flush=True)
    repository.publish(client, notes=notes)
    if repository.latest_version() != APP_VERSION:
        raise ValueError('The latest update pointer is incorrect')
    versions = [row['version'] for row in repository.versions()]
    for version in versions:
        metadata = repository.release(version)
        program = repository_path / 'versions' / version / 'program.zip'
        if file_hash(program) != metadata['archive']['sha256']:
            raise ValueError('An archived version checksum is incorrect')
    print('Update versions: ' + ', '.join(versions), flush=True)
    release.mkdir()
    for label, source in (('client', client), ('server', server), ('analysis', analysis)):
        shutil.copytree(source, release / label)
    formations = release / 'formations'
    formations.mkdir()
    write_json(formations / 'team_presets.json', {'schemaVersion': 1, 'preset_teams': teams})
    (formations / '使用说明.txt').write_text(
        f'本次客户端第4页的当前配置快照，共{len(teams)}套队伍。\n'
        '可在第4页点击“导入编队文件”，选择 team_presets.json，核对差异后应用。\n', encoding='utf-8-sig')
    validation = validate_release_config(release / 'client')
    manifest = dict(version=APP_VERSION, packaged_date=release_date,
                    client='client/' + client_executable(client).name, manager='client/' + MANAGER_EXECUTABLE,
                    server='server/liming_battle_records_server.exe',
                    analysis='analysis/liming_battle_analysis.exe', formations=len(teams),
                    public_datasets={key: len(value) for key, value in bundle['datasets'].items()},
                    update_versions=versions, validation=validation)
    write_json(release / 'release_manifest.json', manifest)
    (release / '使用说明.txt').write_text(
        f'黎明界迷宫助手 V{APP_VERSION} 完整合集（{release_date}）\n\n'
        '1. 双击 client 内的多开账户管理.exe，选中账号后点击“打开助手”。完整保留 client 目录内资源。\n'
        '2. 完整服务端：server\\start_server.bat，默认15565端口，说明见server\\README.md。\n'
        '   新页面数据接口与程序更新存档已随包提供；本包不自动部署线上服务器。\n'
        '3. 独立汇总分析：analysis\\liming_battle_analysis.exe。\n'
        f'4. 当前{len(teams)}套队伍配置：formations\\team_presets.json，可在第4页导入。\n'
        '5. 多账号选择后显示对应助手的当前操作与日志，左侧名称使用本地账号名称。\n'
        '   ADB地址、账号绑定、运行记忆和加密账号统一保存在 Windows 文档中的 LmjAutoManage。\n'
        '   升级前退出旧版；首次启动自动补齐历史数据，每个旧目录只迁移一次，已有文件不覆盖。\n'
        '6. 服务器升级请保留原data、公开数据、updates、client_versions和自定义server_settings.json。\n'
        '   之后只需向client_versions投放完整客户端ZIP或文件夹，程序会自动识别新版本。\n'
        '   服务端首页的版本更新日志管理可选择各版本填写说明，保存后客户端即可显示。\n'
        '7. 同时提供客户端、完整服务端、服务端补丁和分析工具ZIP，每个ZIP附SHA256文件。\n', encoding='utf-8-sig')
    (release / '本次更新与验证.txt').write_text(
        f'{release_date} V{APP_VERSION} 重新编译完整合集\n\n'
        '多账号管理去掉自定义标签名称，直接显示本地账号名称。\n'
        '选择账号后默认显示对应进程的当前操作和最近日志，切换账号或启动新会话会切换日志。\n'
        '服务端新增client_versions自动识别目录，目录名可配置，运行时投放新版本无需重启。\n'
        '已有同号版本保留，新加入的最高版本默认发布；补放旧版不会撤销手动回退。\n'
        '保留多账号本地记忆、ADB选择和输入、自动登录、队伍页面提速与页面数据更新。\n'
        '修复分析工具在空记录或没有符合条件的队伍时，导出编队弹出未处理异常的问题。\n'
        '空结果不会创建空队伍文件，也不会覆盖原导出；统计CSV仍可导出。\n'
        '验证范围包括账号配置与日志隔离、设备占用保护、版本自动识别与升级回退。\n'
        '客户端构建执行真实OCR运行检查，配置与发布包执行隐私检查。\n'
        '没有使用真实账号登录或执行游戏操作。\n'
        '有数据库资料但本地缺少标准缩略图的商品保留名称、ID与售价，采用无图标展示；\n'
        '源配置文件保持不变，自定义图片和识别模板仍须存在。\n', encoding='utf-8-sig')
    results = []
    for suffix, folder, prefix in (('_client', client, 'client'), ('_analysis', analysis, 'analysis'),
                                   ('_server_patch', patch_source, 'server'),
                                   ('_server', server, 'server'), ('_full', release, name)):
        target = ROOT / 'dist' / (('V' + APP_VERSION) if suffix == '_client' else (name + suffix))
        results.append(archive(folder, Path(str(target) + '.zip'), prefix))
    write_json(ROOT / 'dist' / (name + '_packages.json'), dict(release=manifest, archives=results))
    return results


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--release-name', required=True)
    parser.add_argument('--date', required=True)
    args = parser.parse_args()
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', args.date):
        parser.error('Use YYYY-MM-DD for --date')
    print(json.dumps(assemble(args.release_name, args.date), ensure_ascii=False), flush=True)
