"""Small private operational status summaries for the read-only front end."""
import json
from .paths import check_path

def apply(paths,report):
    if report.get('scope_id')!='all':return report
    result={}
    for name in ('backup','daily','market','card-email'):
        file=paths.state/(name+'-status.json')
        if file.exists():
            check_path(file,False)
            if file.is_symlink() or file.stat().st_size>65536:continue
            result[name]=json.loads(file.read_text())
    report.setdefault('analytics',{})['automation']=result
    from .card_mail import summary
    report['analytics']['card_email']=summary(paths)
    return report
