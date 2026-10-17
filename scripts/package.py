"""Explicit allowlist packaging; never walk parent V4 data or Git history."""
from pathlib import Path
import hashlib
import json
import re
import zipfile

ROOT = Path(__file__).resolve().parents[1]
TOP = {'README.md','Install.cmd','Start.cmd','bootstrap.py','main.py','requirements.txt',
       'requirements-dev.txt','requirements-lock.txt','.gitignore','LICENSE-PENDING.md'}
FOLDERS = {'pac': {'.py','.html','.css','.js'}, 'tests': {'.py'}, 'templates': {'.md'},
           'docs': {'.md','.csv'}, 'scripts': {'.py'}}


def files():
    result = [ROOT/n for n in TOP if (ROOT/n).is_file()]
    for directory, extensions in FOLDERS.items():
        result.extend(p for p in (ROOT/directory).rglob('*') if p.is_file() and p.suffix in extensions and '__pycache__' not in p.parts)
    return sorted(result)


def build():
    selected = files()
    manifest = {}
    for path in selected:
        data = path.read_bytes()
        text = data.decode('utf-8-sig')
        if re.search(r'(?:pcp_|ghp_|github_pat_)[A-Za-z0-9_-]{24,}', text):
            raise ValueError('Possible credential in ' + path.name)
        normalized = text.replace('\\\\', '/').replace('\\', '/').casefold()
        private_locations = (str(ROOT.parent).replace('\\','/').casefold(), str(Path.home()).replace('\\','/').casefold())
        if any(location in normalized for location in private_locations):
            raise ValueError('Private machine path in ' + path.name)
        manifest[path.relative_to(ROOT).as_posix()] = hashlib.sha256(data).hexdigest()
    dest = ROOT/'dist'
    dest.mkdir(exist_ok=True)
    archive = dest/'PersonalAIContext-0.2.0a1-PrivatePreview.zip'
    with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as z:
        for path in selected:
            z.write(path,'PersonalAIContextPreview/'+path.relative_to(ROOT).as_posix())
        z.writestr('PersonalAIContextPreview/MANIFEST.json', json.dumps({'format_version':1,'sha256':manifest},indent=2))
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    (dest/(archive.name+'.sha256')).write_text(digest+'  '+archive.name+'\n',encoding='utf-8')
    print(json.dumps({'archive':str(archive),'files':len(selected),'sha256':digest,'published':False}))


if __name__ == '__main__':
    build()
