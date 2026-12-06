// MLB Trade Desk analytics engine
// Transparent decision-support models. Inputs are estimates unless explicitly sourced.
export const clamp=(v,min,max)=>Math.max(min,Math.min(max,v));
export const sum=(xs,fn=x=>x)=>xs.reduce((a,x)=>a+fn(x),0);
export const average=xs=>xs.length?sum(xs)/xs.length:0;
export const ageMultiplier=(age,role="hitter")=>{
  const peak=role==="pitcher"?27:28, decline=role==="pitcher"?.19:.16;
  return age<peak?1+Math.min(.18,(peak-age)*.035):Math.max(.55,1-(age-peak)*decline/100);
};
export function regressTalent(rateWar,{sample=1,role="hitter",prior}={}){
  const leaguePrior=prior??(role==="pitcher"?1.8:2.0);
  const reliability=clamp(sample,0,1);
  const weight=.35+.55*reliability;
  return rateWar*weight+leaguePrior*(1-weight);
}
export function projectPlayer(player,{horizon=5,discount=.92,replacementWAR=0}={}){
  const role=player.role||(["SP","RP","P"].includes(player.position)?"pitcher":"hitter");
  const baseline=regressTalent(player.rateWAR??player.war??0,{sample:player.sample??.65,role,prior:player.prior});
  const rows=[];
  for(let year=1;year<=horizon;year++){
    const age=(+player.age||27)+year-1;
    const ageFactor=ageMultiplier(age,role);
    const talent=baseline*ageFactor;
    const workload=role==="pitcher"?(player.position==="RP"?.52:.82):(player.position==="C"?.76:.88);
    const ageAvailability=clamp(1-Math.max(0,age-30)*.012,.68,1);
    const injuryAvailability=1-clamp(+player.injuryAbsence||0,0,.7);
    const playingTime=clamp((player.playingTime??workload)*ageAvailability*injuryAvailability,.15,1);
    const war=Math.max(-1.5,(talent*playingTime)+replacementWAR*(1-playingTime));
    const controlled=year<=(+player.control||0);
    const annualSalary=controlled?(+player.salary||0)/Math.max(1,+player.control||1):0;
    const marketValue=war*(player.dollarPerWAR||8.5);
    const surplus=controlled?marketValue-annualSalary:0;
    rows.push({year,age,talentWAR:talent,playingTime,injuryAvailability,war:controlled?war:0,uncontrolledWAR:war,controlled,salary:annualSalary,marketValue,surplus,discountedSurplus:surplus*Math.pow(discount,year-1)});
  }
  return {player,role,baselineWAR:baseline,seasons:rows,totalWAR:sum(rows,r=>r.war),surplusValue:sum(rows,r=>r.discountedSurplus)};
}
export function prospectOutcomes(prospect){
  const grades=clamp(+prospect.grade||45,20,80);
  const ageAdj=clamp(1-(+(prospect.age||21)-20)*.035,.55,1.12);
  const levelAdj=({R:0.62,A:0.72,"A+":0.8,AA:.9,AAA:1})[prospect.level]||.75;
  const hit=clamp(.12+(grades-20)*.009, .12,.68)*ageAdj*levelAdj;
  const regular=clamp(hit*.46,.04,.48),star=clamp(hit*.13,.01,.18);
  const bust=1-clamp(hit,.04,.75);
  const expectedWAR=star*22+Math.max(0,regular-star)*10+Math.max(0,hit-regular)*3.5;
  return {probabilityMLB:hit,probabilityRegular:regular,probabilityStar:star,probabilityBust:bust,expectedCareerWAR:expectedWAR,arrivalYears:prospect.level==="AAA"?1:prospect.level==="AA"?2:prospect.level==="A+"?3:4};
}
export function valueProspect(p){
  const o=prospectOutcomes(p);
  return {...o,expectedSurplus:o.expectedCareerWAR*(p.dollarPerWAR||8.5),riskAdjustedValue:o.expectedCareerWAR*(p.riskDiscount||.7)*(p.dollarPerWAR||8.5)};
}
export function rosterFit(player,teamNeeds={}){
  const pos=player.position||"UTIL";
  const need=clamp(+(teamNeeds[pos]??teamNeeds.default??1),.65,1.4);
  const scarcity=clamp(+(teamNeeds.scarcity?.[pos]??1),.8,1.25);
  return need*scarcity;
}
export function valuePackage(players,teamNeeds={},options={}){
  const projections=players.map(p=>projectPlayer(p,options));
  const production=sum(projections,p=>p.totalWAR*rosterFit(p.player,teamNeeds));
  const surplus=sum(projections,p=>p.surplusValue*rosterFit(p.player,teamNeeds));
  const payroll=sum(players,p=>+p.salary||0);
  return {projections,production,surplus,payroll,players:players.length};
}
export function evaluateTrade({teamA,teamB,sendA=[],sendB=[],horizon=5,discount=.92}){
  const incomingA=valuePackage(sendB,teamA.needs,{horizon,discount});
  const outgoingA=valuePackage(sendA,teamA.needs,{horizon,discount});
  const incomingB=valuePackage(sendA,teamB.needs,{horizon,discount});
  const outgoingB=valuePackage(sendB,teamB.needs,{horizon,discount});
  const scoreA=incomingA.surplus-outgoingA.surplus;
  const scoreB=incomingB.surplus-outgoingB.surplus;
  const netWAR_A=incomingA.production-outgoingA.production;
  const netWAR_B=incomingB.production-outgoingB.production;
  const verdict=score=>score>=3?"ACCEPT":score<=-3?"DECLINE":"NEGOTIATE";
  return {A:{score:scoreA,netWAR:netWAR_A,verdict:verdict(scoreA),incoming:incomingA,outgoing:outgoingA},B:{score:scoreB,netWAR:netWAR_B,verdict:verdict(scoreB),incoming:incomingB,outgoing:outgoingB},horizon};
}
export function simulateSeason({teamWAR=35,baselineWins=81,iterations=10000,rosterVariance=8,seed=17}={}){
  // Seeded PRNG makes results reproducible for identical inputs.
  let state=seed>>>0;
  const rand=()=>{state=(1664525*state+1013904223)>>>0;return state/4294967296;};
  const normal=()=>Math.sqrt(-2*Math.log(Math.max(rand(),1e-9)))*Math.cos(2*Math.PI*rand());
  const wins=[];
  for(let i=0;i<iterations;i++){
    const performance=normal()*rosterVariance;
    const injuries=normal()*2.5;
    const schedule=normal()*1.8;
    wins.push(clamp(baselineWins+(teamWAR-35)+performance+injuries+schedule,35,125));
  }
  wins.sort((a,b)=>a-b);
  const percentile=p=>wins[Math.floor((wins.length-1)*p)];
  const playoffOdds=wins.filter(w=>w>=.88*baselineWins+9).length/wins.length;
  return {iterations,mean:average(wins),p10:percentile(.1),median:percentile(.5),p90:percentile(.9),playoffOdds};
}
export function teamWindow({age=27,projectedWins=81,prospectDepth=50,payrollRoom=0}={}){
  if(projectedWins>=92)return "Championship contender";
  if(projectedWins>=85)return "Contender";
  if(projectedWins>=78)return "Fringe contender";
  if(prospectDepth>=70&&age<=26)return "Developing";
  if(projectedWins<72)return "Rebuilding";
  return "Transitioning";
}
export function findTradePartners({teams,availablePlayers,needByTeam={},maxResults=20}={}){
  const candidates=[];
  for(const seller of teams)for(const buyer of teams){
    if(seller.id===buyer.id)continue;
    for(const p of availablePlayers.filter(x=>x.teamId===seller.id)){
      const fit=rosterFit(p,needByTeam[buyer.id]||{});
      const surplus=projectPlayer(p,{horizon:3}).surplusValue;
      const score=fit*surplus;
      if(fit>1.04)candidates.push({seller:seller.name,buyer:buyer.name,player:p.name,position:p.position,fit,estimatedValue:score,reason:buyer.name+" has an above-neutral need at "+p.position});
    }
  }
  return candidates.sort((a,b)=>b.estimatedValue-a.estimatedValue).slice(0,maxResults);
}
export function compareHistoricalTrade(proposal,history=[]){
  // Similarity ranking only; historical outcomes must be supplied as a verified dataset.
  const norm=x=>String(x||"").toLowerCase();
  return history.map(h=>({...h,similarity:
    (norm(h.position)===norm(proposal.position)?.35:0)+
    Math.max(0,1-Math.abs((h.age||27)-(proposal.age||27))/15)*.25+
    Math.max(0,1-Math.abs((h.war||0)-(proposal.war||0))/6)*.4
  })).sort((a,b)=>b.similarity-a.similarity).slice(0,5);
}
export function explainDecision(teamName,side){
  const sign=side.score>=3?"positive":side.score<=-3?"negative":"borderline";
  const reason=sign==="positive"?"Projected controlled production and contract surplus favor the incoming package.":sign==="negative"?"The value surrendered exceeds the projected return.":"The value gap is small enough that additional prospects, cash or a different player could change the decision.";
  return teamName+": "+reason+" Net projected WAR over the modeled control horizon: "+side.netWAR.toFixed(1)+".";
}
