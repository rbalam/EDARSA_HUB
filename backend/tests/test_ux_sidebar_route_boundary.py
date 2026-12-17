from pathlib import Path
import subprocess
import json


def test_sidebar_route_boundary():
    root = Path(__file__).resolve().parents[2]
    source = (root / 'frontend/src/components/navigation/EnterpriseSidebarMenu.jsx').read_text()
    expression = source.split('const active = ', 1)[1].split(';', 1)[0]
    cases = [['/compras','/compras',False,True],['/compras/ordenes','/compras',False,True],['/compras-historicas','/compras',False,False],['/inventarios','/compras',False,False],['/compras','/compras',True,False],['/compras/ordenes','/compras/',False,True]]
    script = 'const cases = ' + json.dumps(cases) + '; for (const [currentPath,path,comingSoon,expected] of cases) { const item = {path,comingSoon}; if (Boolean(' + expression + ') !== expected) process.exit(1); }'
    subprocess.run(['node','-e',script], check=True)
