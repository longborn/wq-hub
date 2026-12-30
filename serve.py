from backend.api.actions import app, BASE, PORT, StaticFiles
import uvicorn,logging
from datetime import datetime,timezone,timedelta

class DailyLog(logging.Handler):
    def emit(self,record):
        try:
            at=datetime.fromtimestamp(record.created,timezone(timedelta(hours=8)))
            path=BASE/'logs'/f'hub-{at:%Y-%m-%d}.log'
            with path.open('a',encoding='utf-8') as stream:
                stream.write(f'{at.isoformat(timespec="seconds")} {self.format(record)}\n')
        except Exception:
            self.handleError(record)

app.mount('/',StaticFiles(directory=BASE/'dist',html=True),name='app')
if __name__=='__main__':
    (BASE/'logs').mkdir(exist_ok=True)
    logging.basicConfig(level=logging.INFO,format='%(levelname)s %(name)s %(message)s',
                        handlers=[DailyLog()],force=True)
    uvicorn.run(app,host='127.0.0.1',port=PORT,access_log=False,log_config=None)
