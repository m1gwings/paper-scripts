"""Unprivileged PDF build. This process must never receive publication secrets."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tex_environment

# Ubuntu packages that LaTeX packages call through shell escape.
SYSTEM_PACKAGES = {'svg': 'inkscape'}
PACKAGE_USE = re.compile(r'\\(?:usepackage|RequirePackage)\s*(?:\[[^]]*\])?\s*\{([^}]*)\}')


def system_packages(root='.'):
    """Ubuntu packages the sources need beyond TeX, such as Inkscape for the svg package."""
    needed = set()
    for folder, directories, files in os.walk(root):
        directories[:] = [d for d in directories if not d.startswith('.') and d not in tex_environment.IGNORED_SOURCE_DIRECTORIES]
        for name in files:
            if not name.endswith(('.tex', '.sty', '.cls')):
                continue
            try:
                text = (Path(folder)/name).read_text(errors='replace')
            except OSError:
                continue
            text = re.sub(r'(?<!\\)%.*', '', text)
            for match in PACKAGE_USE.finditer(text):
                for package in match.group(1).split(','):
                    if package.strip() in SYSTEM_PACKAGES:
                        needed.add(SYSTEM_PACKAGES[package.strip()])
    return sorted(needed)


def main():
    config = json.loads(Path('.paper/config.json').read_text())
    pinned = tex_environment.load() if tex_environment.MANIFEST.exists() else None
    root = Path(pinned['main'] if pinned else config['root_tex'])
    env = tex_environment.build_environment() if pinned else None
    latexmk = str(tex_environment.binaries_dir(tex_environment.installation_root(pinned['recipe']))/'latexmk') if pinned else 'latexmk'
    mode = tex_environment.COMPILERS[pinned['compiler']] if pinned else '-pdf'
    if root.is_absolute() or '..' in root.parts or str(root).startswith('-') or root.suffix != '.tex':
        raise SystemExit('root_tex must be a relative .tex path inside the repository.')
    if not root.is_file() or not root.resolve().is_relative_to(Path.cwd().resolve()):
        raise SystemExit('Root TeX file missing or outside repository.')
    build_out = Path('output') / root.parent
    if any(path.is_symlink() for path in (build_out, *build_out.parents)):
        raise SystemExit('Refusing symlinked build output directory.')
    build_out.mkdir(parents=True, exist_ok=True)
    tex_environment.prepare_auxiliary_tree(build_out)
    env = tex_environment.configure_job_environment(env, root, build_out, pinned) if pinned else env
    command = [latexmk, '-norc', mode, '-jobname=output'] if pinned and pinned.get('jobname') == 'output' else [latexmk, '-norc', mode]
    subprocess.run([*command, ('-shell-escape' if pinned and pinned.get('shell_escape') == 'enabled' else '-no-shell-escape'), '-halt-on-error',
                    '-interaction=nonstopmode', '-file-line-error',
                    f'-outdir={build_out}', f'-auxdir={build_out}', str(root)],
                   check=True, timeout=600, env=env)
    if pinned:
        drift = tex_environment.differences(build_out/('output.log' if pinned.get('jobname') == 'output' else root.stem+'.log'), pinned, strict=False)
        if drift:
            raise SystemExit('Overleaf environment drift:\n'+'\n'.join(drift))
    pdf = build_out / ('output.pdf' if pinned and pinned.get('jobname') == 'output' else root.stem + '.pdf')
    if not pdf.is_file() or pdf.is_symlink():
        raise SystemExit('Expected PDF output is missing.')
    out = Path('.paper-preview')
    if out.is_symlink():
        raise SystemExit('Refusing symlinked preview directory.')
    out.mkdir(exist_ok=True)
    target = out / 'paper.pdf'
    if target.is_symlink():
        raise SystemExit('Refusing symlinked PDF output.')
    shutil.copyfile(pdf, target)


if __name__ == '__main__':
    if sys.argv[1:] == ['--system-packages']:
        print(' '.join(system_packages()))
    else:
        main()
