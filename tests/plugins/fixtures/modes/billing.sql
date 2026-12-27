WITH filtered AS (
 SELECT p.p,p.closes,p.snap,b.* FROM periods p JOIN bills b
 ON b.seen<=p.snap AND b.paid=1 AND b.posted>=p.opens AND b.posted<p.closes
 WHERE NOT EXISTS (SELECT 1 FROM bills x WHERE x.id=b.id AND x.seen<=p.snap AND (x.seen,x.rev)>(b.seen,b.rev))
), net AS (
 SELECT f.p,f.id,f.posted,MAX(0,f.cents-COALESCE((
  SELECT SUM(r.cents) FROM refunds r WHERE r.bill=f.id AND r.ok=1 AND r.eff<f.closes AND r.seen<=f.snap
  AND NOT EXISTS (SELECT 1 FROM refunds x WHERE x.bill=r.bill AND x.ref=r.ref AND x.seen<=f.snap AND (x.seen,x.rev)>(r.seen,r.rev))
 ),0)) AS amt FROM filtered f
), raw AS (
 SELECT p,id,usr,amt,amt*w numer,SUM(w) OVER(PARTITION BY p,id) den, COALESCE((
    SELECT b FROM history WHERE usr=s.usr AND since<=n.posted ORDER BY since DESC,seq DESC LIMIT 1
 ),0) b FROM net n JOIN shares s ON s.bill=n.id
), cuts AS (
 SELECT p,id,b,numer/den + (ROW_NUMBER() OVER(PARTITION BY p,id ORDER BY numer%den DESC,usr) <= amt-SUM(numer/den) OVER(PARTITION BY p,id)) AS c FROM raw
), one AS (
 SELECT p,b,id,sum(c) amt FROM cuts GROUP BY p,b,id HAVING sum(c)>0
)
SELECT a.p,d.b,COUNT(o.id),COALESCE(SUM(o.amt),0),
COALESCE((SELECT id FROM one WHERE p=a.p AND b=d.b ORDER BY amt DESC,id LIMIT 1),0)
FROM periods a CROSS JOIN branches d LEFT JOIN one o ON o.p=a.p AND o.b=d.b
GROUP BY a.p,d.b ORDER BY a.p,d.b
