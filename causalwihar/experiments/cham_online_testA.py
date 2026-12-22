"""Chấm online và offline trên Test-A: F1 6 lớp (phần có nhãn) và số đợt FALL nhầm trên TOÀN dòng (kể cả phần không nhãn, dung sai 4 s)."""
import pickle, numpy as np, os
from sklearn.metrics import precision_recall_fscore_support as prf
D=os.path.join(os.path.dirname(os.path.abspath(__file__)),"../../data/phuc_data/thi_nghiem/thu_nhanh/final_ct18/online_testA"); K=["FALL","LIE_DOWN","DOWN","WALK","EMPTY","KHAC"]; Y=[];A={"offline":[],"online":[]}; extra={"offline":0,"online":0}; fa={"offline":0,"online":0}; hit={"offline":0,"online":0}; nN=nall=0; inNone={"offline":0,"online":0}
for i in range(5):
    r=[pickle.load(open(f"{D}/on_{i}_{h}.pkl","rb")) for h in (0,1)]; on=r[0]["on"].copy(); a=r[1]["A0"]; b=r[1]["A1"]; on[a:b]=r[1]["on"][a:b]
    y=r[0]["y"]; m=np.array([v is not None for v in y]); Y.append(y[m].astype(str)); nN+=(~m).sum(); nall+=len(m)
    for t,p in (("offline",r[0]["ref"]),("online",on)):
        q=np.array(K)[p.argmax(1)]; A[t].append(q[m]); f=q=="FALL"; inNone[t]+=(f&~m).sum()
        d=np.flatnonzero(np.diff(np.r_[0,f.astype(int),0])); yf=np.array([v=="FALL" for v in y])
        for s,e in zip(d[::2],d[1::2]):
            near=yf[max(0,s-8):e+8].any()          # đợt FALL cách cú ngã thật ≤4 s thì coi là đúng
            fa[t]+= not near
        g=np.flatnonzero(np.diff(np.r_[0,yf.astype(int),0]))
        hit[t]+=sum(f[s:e].any() for s,e in zip(g[::2],g[1::2]))
Yc=np.concatenate(Y); print("window",nall,"không nhãn",nN,f"{nN/nall:.1%}")
for t in A:
    P=np.concatenate(A[t]); p,r,f,_=prf(Yc,P,labels=K,zero_division=0)
    print(t,"macro %.3f"%f.mean()," ".join(f"{k}:{v:.3f}" for k,v in zip(K,f)),"| D->E %.2f%%"%(100*(P[Yc=="DOWN"]=="EMPTY").mean()),"| ngã bắt",hit[t],"/40 | đợt FALL nhầm trên TOÀN dòng",fa[t],"(%.2f/h)"%(fa[t]/(nall*.5/3600)),"| window FALL rơi vào vùng không nhãn",inNone[t])
