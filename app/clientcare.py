from __future__ import annotations
import os, json, sqlite3, uuid, smtplib, asyncio
from pathlib import Path
from datetime import datetime, timezone, timedelta
from email.message import EmailMessage
from typing import Optional
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, EmailStr, Field

DB = Path(os.getenv('GEOFORGE_DB', Path(__file__).resolve().parent / 'catalog.sqlite3'))
router = APIRouter(prefix='/api/clientcare', tags=['ClientCare'])

def now(): return datetime.now(timezone.utc).isoformat()
def db():
    c=sqlite3.connect(DB); c.row_factory=sqlite3.Row; return c

def init_clientcare():
    with db() as c:
        c.executescript('''
        CREATE TABLE IF NOT EXISTS cc_clients(
          id TEXT PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL, phone TEXT, organisation TEXT,
          consent_email INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1,
          created_at TEXT NOT NULL, notes TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS cc_projects(
          id TEXT PRIMARY KEY, client_id TEXT NOT NULL, title TEXT NOT NULL, description TEXT DEFAULT '',
          status TEXT NOT NULL DEFAULT 'delivered', dataset_ids TEXT NOT NULL DEFAULT '[]',
          delivered_at TEXT, check_interval_hours INTEGER NOT NULL DEFAULT 168,
          next_check_at TEXT, created_at TEXT NOT NULL,
          FOREIGN KEY(client_id) REFERENCES cc_clients(id)
        );
        CREATE TABLE IF NOT EXISTS cc_followups(
          id TEXT PRIMARY KEY, project_id TEXT NOT NULL UNIQUE, token TEXT NOT NULL UNIQUE,
          due_at TEXT NOT NULL, sent_at TEXT, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS cc_feedback(
          id TEXT PRIMARY KEY, project_id TEXT NOT NULL, rating INTEGER NOT NULL,
          feedback TEXT DEFAULT '', submitted_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS cc_qa_runs(
          id TEXT PRIMARY KEY, project_id TEXT NOT NULL, status TEXT NOT NULL, score INTEGER NOT NULL,
          findings TEXT NOT NULL, started_at TEXT NOT NULL, finished_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS cc_requests(
          id TEXT PRIMARY KEY, project_id TEXT NOT NULL, client_id TEXT NOT NULL,
          title TEXT NOT NULL, description TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'new',
          priority TEXT NOT NULL DEFAULT 'normal', attachment_dataset_id TEXT,
          resolution_note TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS cc_campaigns(
          id TEXT PRIMARY KEY, subject TEXT NOT NULL, body TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'draft',
          audience TEXT NOT NULL DEFAULT 'consented', created_at TEXT NOT NULL, sent_at TEXT
        );
        CREATE TABLE IF NOT EXISTS cc_activity(
          id TEXT PRIMARY KEY, event TEXT NOT NULL, detail TEXT NOT NULL, level TEXT NOT NULL DEFAULT 'info', created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS cc_settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        ''')
        defaults={'qa_enabled':'1','followups_enabled':'0','auto_repair_enabled':'0','newsletter_enabled':'0','qa_interval_hours':'168','last_scheduled_check':''}
        for k,v in defaults.items(): c.execute('INSERT OR IGNORE INTO cc_settings(key,value) VALUES(?,?)',(k,v))
        c.commit()

def activity(event, detail, level='info'):
    with db() as c:
        c.execute('INSERT INTO cc_activity VALUES(?,?,?,?,?)',(str(uuid.uuid4()),event,detail,level,now())); c.commit()

def settings():
    with db() as c: return {r['key']:r['value'] for r in c.execute('SELECT * FROM cc_settings')}
def set_settings(values):
    allowed={'qa_enabled','followups_enabled','auto_repair_enabled','newsletter_enabled','qa_interval_hours'}
    with db() as c:
        for k,v in values.items():
            if k not in allowed: raise HTTPException(400,f'Unsupported setting: {k}')
            c.execute('INSERT INTO cc_settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',(k,str(v)))
        c.commit()
    activity('Automation settings updated',json.dumps(values))

class ClientIn(BaseModel):
    name:str=Field(min_length=2,max_length=160); email:str=Field(min_length=5,max_length=254)
    phone:Optional[str]=None; organisation:Optional[str]=None; consent_email:bool=False; notes:str=''
class ProjectIn(BaseModel):
    client_id:str; title:str=Field(min_length=2,max_length=180); description:str=''
    dataset_ids:list[str]=[]; delivered_at:Optional[str]=None; check_interval_hours:int=Field(default=168,ge=1,le=8760)
class RequestIn(BaseModel):
    project_id:str; title:str=Field(min_length=3,max_length=180); description:str=Field(min_length=3,max_length=5000)
    priority:str='normal'; attachment_dataset_id:Optional[str]=None
class ResolveIn(BaseModel):
    resolution_note:str=Field(min_length=3,max_length=3000); revised_dataset_id:Optional[str]=None; notify_client:bool=True
class CampaignIn(BaseModel):
    subject:str=Field(min_length=3,max_length=180); body:str=Field(min_length=5,max_length=20000); audience:str='consented'

@router.get('/overview')
def overview():
    with db() as c:
        count=lambda q: c.execute(q).fetchone()[0]
        clients=count('SELECT COUNT(*) FROM cc_clients WHERE active=1')
        projects=count('SELECT COUNT(*) FROM cc_projects')
        pending=count("SELECT COUNT(*) FROM cc_requests WHERE status IN ('new','under_review','approved')")
        failed=count("SELECT COUNT(*) FROM cc_qa_runs WHERE status='failed'")
        feedback_count=count('SELECT COUNT(*) FROM cc_feedback')
        avg_rating=c.execute('SELECT AVG(rating) FROM cc_feedback').fetchone()[0]
        latest=[dict(r) for r in c.execute('SELECT * FROM cc_activity ORDER BY created_at DESC LIMIT 15')]
        due=[dict(r) for r in c.execute("SELECT id,title,next_check_at FROM cc_projects WHERE next_check_at IS NOT NULL AND next_check_at<=?",(now(),))]
    return {'clients':clients,'projects':projects,'pending_requests':pending,'failed_checks':failed,'feedback_count':feedback_count,'average_rating':round(avg_rating,2) if avg_rating is not None else None,'due_checks':len(due),'activity':latest,'due_projects':due,'settings':settings()}

@router.get('/clients')
def clients(q:Optional[str]=None):
    with db() as c:
        rows=c.execute('SELECT * FROM cc_clients WHERE active=1 ORDER BY created_at DESC').fetchall()
    out=[dict(r) for r in rows]
    if q: out=[r for r in out if q.lower() in (r['name']+' '+r['email']+' '+(r['organisation'] or '')).lower()]
    for r in out: r['consent_email']=bool(r['consent_email'])
    return {'items':out}

@router.post('/clients')
def add_client(x:ClientIn):
    cid=str(uuid.uuid4())
    with db() as c:
        c.execute('INSERT INTO cc_clients(id,name,email,phone,organisation,consent_email,created_at,notes) VALUES(?,?,?,?,?,?,?,?)',(cid,x.name,x.email,x.phone,x.organisation,int(x.consent_email),now(),x.notes)); c.commit()
    activity('Client created',f'{x.name} ({x.email})')
    return {'id':cid,'status':'created'}

@router.get('/projects')
def projects():
    with db() as c: rows=c.execute('''SELECT p.*,c.name client_name,c.email client_email FROM cc_projects p JOIN cc_clients c ON c.id=p.client_id ORDER BY p.created_at DESC''').fetchall()
    out=[dict(r) for r in rows]
    for r in out: r['dataset_ids']=json.loads(r['dataset_ids'] or '[]')
    return {'items':out}

@router.post('/projects')
def add_project(x:ProjectIn):
    with db() as c:
        if not c.execute('SELECT id FROM cc_clients WHERE id=?',(x.client_id,)).fetchone(): raise HTTPException(404,'Client not found')
        for did in x.dataset_ids:
            if not c.execute('SELECT id FROM datasets WHERE id=?',(did,)).fetchone(): raise HTTPException(404,f'Dataset not found: {did}')
        pid=str(uuid.uuid4()); delivered=x.delivered_at or now(); next_check=(datetime.now(timezone.utc)+timedelta(hours=x.check_interval_hours)).isoformat()
        c.execute('INSERT INTO cc_projects VALUES(?,?,?,?,?,?,?,?,?,?)',(pid,x.client_id,x.title,x.description,'delivered',json.dumps(x.dataset_ids),delivered,x.check_interval_hours,next_check,now()))
        followup_due=(datetime.fromisoformat(delivered.replace('Z','+00:00'))+timedelta(days=7)).isoformat()
        c.execute('INSERT INTO cc_followups VALUES(?,?,?,?,?,?)',(str(uuid.uuid4()),pid,str(uuid.uuid4()),followup_due,None,now())); c.commit()
    activity('GIS project registered',x.title)
    return {'id':pid,'status':'created'}

@router.get('/requests')
def requests(status:Optional[str]=None):
    sql='SELECT r.*,p.title project_title,c.name client_name,c.email client_email FROM cc_requests r JOIN cc_projects p ON p.id=r.project_id JOIN cc_clients c ON c.id=r.client_id'
    args=[]
    if status: sql+=' WHERE r.status=?'; args.append(status)
    sql+=' ORDER BY r.created_at DESC'
    with db() as c: return {'items':[dict(r) for r in c.execute(sql,args)]}

@router.post('/requests')
def add_request(x:RequestIn):
    with db() as c:
        p=c.execute('SELECT client_id FROM cc_projects WHERE id=?',(x.project_id,)).fetchone()
        if not p: raise HTTPException(404,'Project not found')
        rid=str(uuid.uuid4()); c.execute('INSERT INTO cc_requests VALUES(?,?,?,?,?,?,?,?,?,?,?)',(rid,x.project_id,p['client_id'],x.title,x.description,'new',x.priority if x.priority in ('low','normal','high','urgent') else 'normal',x.attachment_dataset_id,None,now(),now())); c.commit()
    activity('Client change request received',x.title,'warning')
    return {'id':rid,'status':'new'}

@router.post('/requests/{request_id}/approve')
def approve_request(request_id:str):
    with db() as c:
        cur=c.execute("UPDATE cc_requests SET status='approved',updated_at=? WHERE id=? AND status IN ('new','under_review')",(now(),request_id)); c.commit()
        if cur.rowcount==0: raise HTTPException(409,'Request is not awaiting approval')
    activity('Revision approved',request_id,'warning')
    return {'id':request_id,'status':'approved','note':'Approval recorded. GIS processing must now be performed and verified before completion.'}

# SMTP is deliberately opt-in. Without credentials, email actions are logged as unavailable, never silently simulated.
def send_email(to,subject,body):
    host=os.getenv('SMTP_HOST'); user=os.getenv('SMTP_USER'); password=os.getenv('SMTP_PASSWORD'); sender=os.getenv('SMTP_FROM',user or '')
    if not all([host,user,password,sender]): raise HTTPException(503,'Email is not configured. Set SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD and SMTP_FROM.')
    msg=EmailMessage(); msg['From']=sender; msg['To']=to; msg['Subject']=subject; msg.set_content(body)
    port=int(os.getenv('SMTP_PORT','587'))
    with smtplib.SMTP(host,port,timeout=25) as s:
        s.starttls(); s.login(user,password); s.send_message(msg)

@router.post('/requests/{request_id}/resolve')
def resolve_request(request_id:str,x:ResolveIn):
    with db() as c:
        r=c.execute('SELECT r.*,c.email,c.name,p.title project_title FROM cc_requests r JOIN cc_clients c ON c.id=r.client_id JOIN cc_projects p ON p.id=r.project_id WHERE r.id=?',(request_id,)).fetchone()
        if not r: raise HTTPException(404,'Request not found')
        if r['status']!='approved': raise HTTPException(409,'Approve the request before marking it complete')
        if x.revised_dataset_id and not c.execute('SELECT id FROM datasets WHERE id=?',(x.revised_dataset_id,)).fetchone(): raise HTTPException(404,'Revised dataset not found')
        c.execute("UPDATE cc_requests SET status='completed',resolution_note=?,updated_at=? WHERE id=?",(x.resolution_note,now(),request_id)); c.commit()
    email_status='not_requested'
    if x.notify_client:
        try:
            send_email(r['email'],f"GIS update completed: {r['project_title']}",f"Hello {r['name']},\n\nYour requested update for {r['project_title']} has been completed.\n\nResolution: {x.resolution_note}\n\nPlease contact us if you need any further assistance.\n\nGeoForge GIS")
            email_status='sent'
        except HTTPException as e: email_status=f'not_sent: {e.detail}'
    activity('Client revision completed',f"{r['project_title']}: {x.resolution_note}",'success')
    return {'id':request_id,'status':'completed','email_status':email_status,'revised_dataset_id':x.revised_dataset_id}

@router.post('/projects/{project_id}/check')
def run_project_check(project_id:str):
    with db() as c:
        p=c.execute('SELECT * FROM cc_projects WHERE id=?',(project_id,)).fetchone()
        if not p: raise HTTPException(404,'Project not found')
        ids=json.loads(p['dataset_ids'] or '[]')
        findings=[]
        for did in ids:
            d=c.execute('SELECT * FROM datasets WHERE id=?',(did,)).fetchone()
            if not d: findings.append({'dataset_id':did,'severity':'error','message':'Dataset record is missing'}); continue
            path=Path(d['path'])
            if not path.exists(): findings.append({'dataset_id':did,'severity':'error','message':'Stored file is missing'}); continue
            if path.stat().st_size!=d['size_bytes']: findings.append({'dataset_id':did,'severity':'warning','message':'File size differs from catalogue record'})
            if not d['crs']: findings.append({'dataset_id':did,'severity':'warning','message':'Coordinate reference system is missing or unknown'})
            if d['kind']=='raster' and (not d['width'] or not d['height'] or not d['bands']): findings.append({'dataset_id':did,'severity':'error','message':'Raster dimensions or band metadata are invalid'})
            if d['kind']=='vector' and d['feature_count'] is not None and d['feature_count']==0: findings.append({'dataset_id':did,'severity':'warning','message':'Vector dataset contains no features'})
        if not ids: findings.append({'severity':'info','message':'No datasets are linked to this project yet'})
        errors=sum(1 for f in findings if f['severity']=='error'); warnings=sum(1 for f in findings if f['severity']=='warning')
        score=max(0,100-errors*30-warnings*10); status='failed' if errors else ('warning' if warnings else 'passed')
        rid=str(uuid.uuid4()); t=now()
        c.execute('INSERT INTO cc_qa_runs VALUES(?,?,?,?,?,?,?)',(rid,project_id,status,score,json.dumps(findings),t,t))
        next_check=(datetime.now(timezone.utc)+timedelta(hours=p['check_interval_hours'])).isoformat()
        c.execute('UPDATE cc_projects SET next_check_at=? WHERE id=?',(next_check,project_id)); c.commit()
    activity('GIS quality check finished',f"{p['title']}: {status}, score {score}/100",'error' if errors else 'success')
    return {'id':rid,'project_id':project_id,'status':status,'score':score,'findings':findings,'finished_at':t}

@router.get('/projects/{project_id}/checks')
def project_checks(project_id:str):
    with db() as c: rows=c.execute('SELECT * FROM cc_qa_runs WHERE project_id=? ORDER BY started_at DESC LIMIT 30',(project_id,)).fetchall()
    out=[dict(r) for r in rows]
    for r in out: r['findings']=json.loads(r['findings'])
    return {'items':out}

class FeedbackIn(BaseModel):
    token:str; rating:int=Field(ge=1,le=5); feedback:str=Field(default='',max_length=3000)

@router.get('/feedback/{token}')
def feedback_context(token:str):
    with db() as c:
        r=c.execute('SELECT p.title,c.name FROM cc_followups f JOIN cc_projects p ON p.id=f.project_id JOIN cc_clients c ON c.id=p.client_id WHERE f.token=? AND f.sent_at IS NOT NULL',(token,)).fetchone()
        if not r: raise HTTPException(404,'Feedback link is invalid or has expired')
        if c.execute('SELECT id FROM cc_feedback WHERE project_id=(SELECT project_id FROM cc_followups WHERE token=?)',(token,)).fetchone(): raise HTTPException(409,'Feedback has already been submitted')
    return {'project_title':r['title'],'client_name':r['name']}

@router.post('/feedback')
def submit_feedback(x:FeedbackIn):
    with db() as c:
        f=c.execute('SELECT project_id FROM cc_followups WHERE token=? AND sent_at IS NOT NULL',(x.token,)).fetchone()
        if not f: raise HTTPException(404,'Feedback link is invalid or has expired')
        if c.execute('SELECT id FROM cc_feedback WHERE project_id=?',(f['project_id'],)).fetchone(): raise HTTPException(409,'Feedback already submitted')
        c.execute('INSERT INTO cc_feedback VALUES(?,?,?,?,?)',(str(uuid.uuid4()),f['project_id'],x.rating,x.feedback,now())); c.commit()
    activity('Client feedback received',f'Project {f["project_id"]}: {x.rating}/5','success')
    return {'status':'received'}

@router.get('/settings')
def get_settings(): return settings()
@router.patch('/settings')
def patch_settings(payload:dict):
    set_settings(payload); return settings()

@router.post('/campaigns')
def create_campaign(x:CampaignIn):
    cid=str(uuid.uuid4())
    with db() as c: c.execute('INSERT INTO cc_campaigns VALUES(?,?,?,?,?,?,?)',(cid,x.subject,x.body,'draft',x.audience,now(),None)); c.commit()
    activity('Newsletter draft created',x.subject)
    return {'id':cid,'status':'draft'}

@router.get('/campaigns')
def campaigns():
    with db() as c: rows=[dict(r) for r in c.execute('SELECT * FROM cc_campaigns ORDER BY created_at DESC LIMIT 50')]
    return {'items':rows}

@router.post('/campaigns/{campaign_id}/send')
def send_campaign(campaign_id:str, confirm:bool=Query(False)):
    if not confirm: raise HTTPException(400,'Explicit confirmation is required: pass confirm=true')
    s=settings()
    if s.get('newsletter_enabled')!='1': raise HTTPException(423,'Newsletter publishing is switched off in automation settings')
    with db() as c:
        camp=c.execute('SELECT * FROM cc_campaigns WHERE id=?',(campaign_id,)).fetchone()
        if not camp: raise HTTPException(404,'Campaign not found')
        if camp['status']!='draft': raise HTTPException(409,'Only draft campaigns can be sent')
        audience=c.execute('SELECT email FROM cc_clients WHERE active=1 AND consent_email=1').fetchall()
    if not audience: raise HTTPException(400,'No active clients with email consent')
    sent=0; errors=[]
    for person in audience:
        try: send_email(person['email'],camp['subject'],camp['body']); sent+=1
        except HTTPException as e: errors.append(e.detail); break
        except Exception as e: errors.append(str(e)[:250]); break
    if sent==len(audience):
        with db() as c: c.execute("UPDATE cc_campaigns SET status='sent',sent_at=? WHERE id=?",(now(),campaign_id)); c.commit()
        activity('Newsletter sent',f"{camp['subject']} to {sent} opted-in clients",'success')
    elif sent:
        with db() as c: c.execute("UPDATE cc_campaigns SET status='partial' WHERE id=?",(campaign_id,)); c.commit()
        activity('Newsletter partially sent',f'{sent}/{len(audience)} delivered before error','warning')
    return {'sent':sent,'total':len(audience),'status':'sent' if sent==len(audience) else 'partial_or_failed','errors':errors}

@router.get('/activity')
def activity_feed(limit:int=50):
    with db() as c: return {'items':[dict(r) for r in c.execute('SELECT * FROM cc_activity ORDER BY created_at DESC LIMIT ?',(min(max(limit,1),200),))]}

async def scheduled_checks_loop():
    # Lightweight local scheduler. Production deployments should move this into a dedicated worker.
    while True:
        try:
            s=settings()
            if s.get('qa_enabled')=='1':
                with db() as c:
                    due=[r['id'] for r in c.execute('SELECT id FROM cc_projects WHERE next_check_at IS NOT NULL AND next_check_at<=?',(now(),)).fetchall()]
                for pid in due:
                    try: run_project_check(pid)
                    except Exception as e: activity('Scheduled check failed',str(e)[:300],'error')
            if s.get('followups_enabled')=='1' and all(os.getenv(k) for k in ('SMTP_HOST','SMTP_USER','SMTP_PASSWORD','SMTP_FROM')):
                with db() as c:
                    due_followups=c.execute('''SELECT f.id,f.token,p.title,c.name,c.email FROM cc_followups f JOIN cc_projects p ON p.id=f.project_id JOIN cc_clients c ON c.id=p.client_id WHERE f.sent_at IS NULL AND f.due_at<=? AND c.active=1''',(now(),)).fetchall()
                base=os.getenv('PUBLIC_BASE_URL','http://127.0.0.1:8000').rstrip('/')
                for f in due_followups:
                    try:
                        link=f'{base}/feedback?token={f["token"]}'
                        send_email(f['email'],f'How did we do? {f["title"]}',f"Hello {f['name']},\n\nWe would appreciate your feedback on the GIS work delivered for {f['title']}. Please rate your experience using this secure link: {link}\n\nThank you,\nGeoForge GIS")
                        with db() as c: c.execute('UPDATE cc_followups SET sent_at=? WHERE id=?',(now(),f['id'])); c.commit()
                        activity('Client feedback request sent',f['title'],'success')
                    except Exception as e: activity('Feedback email failed',str(e)[:250],'error')
        except Exception as e: activity('Scheduler error',str(e)[:300],'error')
        await asyncio.sleep(60)
