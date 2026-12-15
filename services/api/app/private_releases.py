"""APK distribution uses the existing administrator session, never public static files."""
import json
import os
from pathlib import Path
from fastapi import Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response

HEADERS = {'Cache-Control':'private, no-store', 'X-Robots-Tag':'noindex, nofollow'}
ASSETS = {'icon.svg','icon-passenger.svg','icon-driver.svg','Roboto-Regular.ttf','Roboto-Bold.ttf'}


def attach_private_releases(app, auth):
    def root():
        return Path(os.getenv('EDU_PRIVATE_RELEASE_DIR','/var/lib/edu-private-releases/current')).resolve()

    def file_in(base, name):
        path = base/name
        if Path(name).name != name or not path.is_file() or path.resolve().parent != base.resolve():
            raise HTTPException(404, 'Файл не найден')
        return path

    @app.get('/admin/apps', include_in_schema=False)
    def redirect():
        return RedirectResponse('/admin/apps/')

    @app.get('/admin/apps/', include_in_schema=False)
    @app.get('/admin/apps/index.html', include_in_schema=False)
    def hub(request:Request):
        try:
            auth(request)
        except HTTPException as error:
            if error.status_code != 401:
                raise
            return RedirectResponse('/admin/pricing.html?next=%2Fadmin%2Fapps%2F',status_code=303,headers=HEADERS)
        page=file_in(root()/'apps','index.html')
        return HTMLResponse(page.read_text(),headers=HEADERS)

    @app.get('/admin/apps/assets/{name}', dependencies=[Depends(auth)], include_in_schema=False)
    def asset(name:str):
        if name not in ASSETS:
            raise HTTPException(404,'Файл не найден')
        return FileResponse(file_in(root()/'assets',name),headers=HEADERS)

    @app.get('/admin/apps/{name}', dependencies=[Depends(auth)], include_in_schema=False)
    def resource(name:str):
        if name not in {'style.css','app.js','releases.json'}:
            raise HTTPException(404,'Файл не найден')
        path=file_in(root()/'apps',name)
        if name=='style.css':
            return Response(path.read_text().replace('../assets/','/admin/apps/assets/'),media_type='text/css',headers=HEADERS)
        return FileResponse(path,headers=HEADERS)

    @app.get('/admin-api/apks/{filename}', dependencies=[Depends(auth)], include_in_schema=False)
    def apk(filename:str):
        base=root()
        manifest=file_in(base/'apps','releases.json')
        catalog=json.loads(manifest.read_text())
        if catalog.get('audience')!='admin':
            raise HTTPException(503,'Каталог закрытых выпусков не готов')
        if filename in {'arina-latest.apk','arina-driver-latest.apk'}:
            role='driver' if filename=='arina-driver-latest.apk' else 'passenger'
            rows=[r for r in catalog['releases'] if r['role']==role]
            if not rows:raise HTTPException(404,'Выпуск не найден')
            filename=max(rows,key=lambda r:r['build'])['filename']
        if not any(r['filename']==filename for r in catalog['releases']):
            raise HTTPException(404,'Выпуск не найден')
        path=file_in(base/'downloads',filename)
        return FileResponse(path,media_type='application/vnd.android.package-archive',filename=filename,headers=HEADERS)
