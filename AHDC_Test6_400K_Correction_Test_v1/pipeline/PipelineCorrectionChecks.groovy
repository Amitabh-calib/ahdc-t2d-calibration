import groovy.json.JsonOutput
import groovy.json.JsonSlurper
import org.jlab.detector.pulse.ModeAHDC
import org.jlab.geom.base.ConstantProvider
import org.jlab.geom.detector.alert.AHDC.AlertDCFactory
import org.jlab.io.hipo.HipoDataEvent
import org.jlab.jnp.hipo4.data.Event
import org.jlab.jnp.hipo4.data.SchemaFactory
import org.jlab.rec.ahdc.Hit.Hit
import org.jlab.rec.ahdc.Hit.HitReader
import org.jlab.rec.alert.projections.TrackProjector
import org.jlab.utils.groups.IndexedTable
import java.security.MessageDigest

// Independent correction contract tests. This does not read or modify a HIPO file.
// Usage: groovy.ui.GroovyMain PipelineCorrectionChecks.groovy HOME native|corrected OUT.json
if (args.length != 3 || !(args[1] in ['native','corrected'])) {
    throw new IllegalArgumentException('Expected HOME native|corrected OUT.json')
}
File home = new File(args[0]).canonicalFile
boolean corrected = args[1] == 'corrected'
File resultFile = new File(args[2]).canonicalFile
def sha = { byte[] b -> MessageDigest.getInstance('SHA-256').digest(b).encodeHex().toString() }
Map pinned = [
    'alert.json':'3960509d23df39706b9822be32d66af96cd5bed0c7c6e67e90892decaca8a7ee',
    'mc.json':'7365e523896705ff15afaec42c66ce9b889ed81b6155be2d98a917c44bd47b05',
    'data.json':'ca943618b9c407033b0ddbfcc2cf420c58877ba042df3ed1544bab22b2e7a5cf',
    'event.json':'d834f3af1b6355508abe9496d3b5873367069b95f08313204883eadeb02212bb',
    'header.json':'d32eb011930e28897e3d0fa1a70255bca53a7e93071954a1dd3b5dc0b2b8b79a'
]
pinned.each { name, hash ->
    assert sha(new File(home, 'native_schemas/'+name).bytes) == hash : 'Schema hash: '+name
}
SchemaFactory sf = new SchemaFactory()
sf.initFromDirectory(new File(home,'native_schemas').absolutePath)
def empty = { -> new HipoDataEvent(new Event(), sf) }
def tracks = { List rows, boolean mc ->
    def e=empty(); def bank=e.createBank(mc?'MC::Particle':'AHDC::track',rows.size())
    rows.eachWithIndex { row, int i ->
        if(mc) {
            bank.setInt('pid', i, (int)row.pid)
            ['vx','vy','vz','px','py','pz','vt'].each {key -> bank.setFloat(key,i,((Number)row[key]).floatValue())}
        } else {
            bank.setInt('trackid',i,(int)row.id)
            ['x','y','z','px','py','pz'].each {key -> bank.setFloat(key,i,((Number)row[key]).floatValue())}
        }
    }
    e.appendBank(bank); e
}
def project = { List rows, boolean mc=false ->
    def p=new TrackProjector(); def e=tracks(rows,mc)
    if(mc) p.projectMCTracks(e); else p.projectTracks(e)
    p
}
def state = { p ->
    [p.barIntersect.x(), p.barIntersect.y(), p.barIntersect.z(),
     p.wedgeIntersect.x(), p.wedgeIntersect.y(), p.wedgeIntersect.z(),
     p.barPathLength, p.wedgePathLength, p.barInPathLength, p.wedgeInPathLength]
}
def equalValues = { List a, List b ->
    a.size()==b.size() && (0..<a.size()).every {i ->
        Double.doubleToLongBits(((Number)a[i]).doubleValue()) == Double.doubleToLongBits(((Number)b[i]).doubleValue())
    }
}
def close = { Number a, Number b -> Math.abs(a.doubleValue()-b.doubleValue()) < 1e-4d }
List checks=[]
def check = { String id, boolean defect, Closure c ->
    Map r=[id:id,kind:defect?'DEFECT':'CONTROL']
    try {
        Map v=c.call(); boolean pass=(boolean)v.remove('contract_pass'); boolean nativeWitness=(boolean)(v.remove('native_witness')?:false)
        r.putAll(v); r.contract_pass=pass
        r.status=defect?(corrected?(pass?'CORRECTION_PASS':'CORRECTION_FAIL'):
            (!pass && nativeWitness?'BASELINE_DEFECT_REPRODUCED':'BASELINE_UNEXPECTED')):(pass?'CONTROL_PASS':'CONTROL_FAIL')
    } catch(Throwable t) {
        r.status='TEST_ERROR'; r.error=t.toString(); r.stack=t.stackTrace.take(8)*.toString()
    }
    checks << r
    println(r.status+' | '+id)
}
Map a=[id:7,x:0d,y:0d,z:5d,px:420d,py:25d,pz:180d]
Map b=[id:19,x:0d,y:0d,z:28d,px:30d,py:410d,pz:120d]
check('PIPE_PROJECTION_ALIAS',true) {
    def references=[state(project([a]).projections[0]),state(project([b]).projections[0])]
    def together=project([a,b]).projections
    def actual=together.collect {state(it)}
    boolean alias=together[0].is(together[1])
    [contract_pass:!alias && equalValues(actual[0],references[0]) && equalValues(actual[1],references[1]),
     native_witness:alias && !equalValues(references[0],references[1]) && equalValues(actual[0],references[1]),
     observed:[same_instance:alias,combined_states:actual],expected:[separate_states:references]]
}
check('PIPE_PROJECTION_TRACK_ID',true) {
    int id=project([a]).projections[0].trackID
    [contract_pass:id==7,native_witness:id==2,expected:7,observed:id]
}
check('PIPE_MC_ID_FIELD',true) {
    def rows=[
        [pid:2212,vx:0d,vy:0d,vz:0.5d,px:0.42d,py:0.025d,pz:0.18d,vt:0d],
        [pid:2212,vx:0d,vy:0d,vz:2.8d,px:0.03d,py:0.41d,pz:0.12d,vt:0d]]
    def out=new ByteArrayOutputStream(); def err=new ByteArrayOutputStream()
    def oldOut=System.out; def oldErr=System.err
    def projected
    try {
        System.setOut(new PrintStream(out,true,'UTF-8')); System.setErr(new PrintStream(err,true,'UTF-8'))
        projected=project(rows,true).projections
    } finally {System.setOut(oldOut);System.setErr(oldErr)}
    def diagnostics=out.toString('UTF-8')+err.toString('UTF-8')
    def ids=projected.collect {it.trackID}
    boolean distinct=!projected[0].is(projected[1])
    [contract_pass:ids==[0,1] && distinct && !diagnostics.contains('entry id'),
     native_witness:diagnostics.contains('entry id'),expected:[ids:[0,1],distinct_objects:true],
     observed:[ids:ids,distinct_objects:distinct,diagnostics:diagnostics.trim()],
     identity_policy:'Zero-based MC::Particle row index, as in native TruthMatch mcindex; not PID or Geant ID.']
}
def waveform = { int shift=0 ->
    [300,300,300,300,320,400,600,900,1200,1500,1500,1400,1200,1000,
     800,600,500,400,340,310,300,300,300,300,300,300,300,300,300,300].collect{it+shift} as short[]
}
def finalRise = { boolean earlier=false ->
    short[] s=[300,300,300,300,300,300,300,300,350,400,2000,1900,1850,1800,
      1750,1700,1650,1600,1550,1500,1450,1400,1300,1100,900,700,500,350,300,300] as short[]
    if(earlier) s[9]=(short)1400
    s
}
def pulse = { short[] s -> new ModeAHDC().extract(null,61,0L,0L,s).get(0) }
check('PIPE_WAVEFORM_BASELINE',true) {
    def p=pulse(waveform());def q=pulse(waveform(100))
    [contract_pass:close(p.pedestal,300) && close(q.pedestal,400),
     native_witness:close(p.pedestal,275.25) && close(q.pedestal,375.25),
     expected:[pedestal:300d,shifted_pedestal:400d],observed:[pedestal:p.pedestal,shifted_pedestal:q.pedestal]]
}
check('PIPE_WAVEFORM_FINAL_RISE',true) {
    short[] s=finalRise();def p=pulse(s);double threshold=0.5d*p.adcMax
    boolean onlyLast=s[9]<threshold && s[10]>=threshold && !(0..<9).any{i ->s[i]<threshold && s[i+1]>=threshold}
    double expected=4d+48d*(9d+(threshold-s[9])/(s[10]-s[9]))
    [contract_pass:onlyLast && p.wftype<=2 && close(p.leadingEdgeTime,expected),
     native_witness:onlyLast && p.wftype==5 && p.leadingEdgeTime==4f,
     expected:[crossing_ns:expected,only_final_interval_crosses:onlyLast],
     observed:[leading_edge_ns:p.leadingEdgeTime,wf_type:p.wftype,threshold:threshold,sample9:s[9],sample10:s[10]]]
}
check('PROJECTION_SINGLE_TRACK_GEOMETRY',false) {
    def s=state(project([a]).projections[0])
    [contract_pass:s.every{Double.isFinite(((Number)it).doubleValue())},observed:s,
     cross_process_contract:'Must remain bit-for-bit equal between native and corrected runs.']
}
check('PROJECTION_LIST_CLEARED',false) {
    def p=project([a,b]);p.projectTracks(empty());boolean missing=p.projections.isEmpty()
    p.projectTracks(tracks([a],false));p.projectTracks(null);boolean nullInput=p.projections.isEmpty()
    [contract_pass:missing && nullInput,observed:[missing_bank_clears:missing,null_event_clears:nullInput]]
}
check('WAVEFORM_SHORT_SENTINEL',false) {
    def p=pulse([300,300,300,300] as short[])
    [contract_pass:p.pedestal== -99f && p.wftype==6,observed:[pedestal:p.pedestal,wf_type:p.wftype]]
}
check('WAVEFORM_CONSTANT_OFFSET_INVARIANCE',false) {
    def p=pulse(waveform());def q=pulse(waveform(100))
    def keys=['adcMax','leadingEdgeTime','trailingEdgeTime','timeOverThreshold','constantFractionTime','wftype']
    Map lhs=keys.collectEntries{[(it):p."$it"]};Map rhs=keys.collectEntries{[(it):q."$it"]}
    [contract_pass:lhs==rhs,observed:[base:lhs,offset_100:rhs]]
}
check('WAVEFORM_EARLIER_CROSSING',false) {
    short[] s=finalRise(true);def p=pulse(s);double threshold=0.5d*p.adcMax
    double expected=4d+48d*(8d+(threshold-s[8])/(s[9]-s[8]))
    [contract_pass:p.wftype<=2 && close(p.leadingEdgeTime,expected),
     expected:expected,observed:[leading_edge_ns:p.leadingEdgeTime,wf_type:p.wftype]]
}
def table = { Map values ->
    def t=new IndexedTable(3,values.keySet().collect{it+'/D'}.join(':'))
    t.addEntry(1,11,1);values.each{k,v->t.setDoubleValue(((Number)v).doubleValue(),k,1,11,1)};t
}
check('PIPE_HIT_CALIBRATION_CONTROL',false) {
    ConstantProvider alignment=[hasConstant:{String key->key.startsWith('/geometry/alert/ahdc/')},
      length:{String key->key.contains('wire_alignment')?576:8},getInteger:{String key,int index->0},
      getDouble:{String key,int index->0d}] as ConstantProvider
    def geometry=new AlertDCFactory().createDetectorCLAS(alignment)
    def e=empty();def adc=e.createBank('AHDC::adc',1)
    adc.setByte('sector',0,(byte)1);adc.setByte('layer',0,(byte)11);adc.setShort('component',0,(short)1)
    adc.setByte('order',0,(byte)0);adc.setInt('ADC',0,1000);adc.setFloat('leadingEdgeTime',0,50f)
    adc.setFloat('timeOverThreshold',0,100f);adc.setFloat('ped',0,300f);adc.setShort('wfType',0,(short)0)
    def rec=e.createBank('REC::Event',1);rec.setFloat('startTime',0,3f);e.appendBanks(adc,rec)
    def cuts=table([t_min:-100d,t_max:1000d,tot_min:0d,tot_max:1000d,adc_min:0d,adc_max:10000d,ped_min:0d,ped_max:1000d])
    def t0=table([t0:10d]);def tot=table([totCorr:2d])
    def t2d=table([p1_int:0d,p1_slope:0.02d,p2_int:0d,p2_slope:0.02d,p3_int:0d,p3_slope:0.02d,
      t1_x0:100d,t1_width:10d,t2_x0:200d,t2_width:10d,z0:0d,z1:0d,z2:0d,extra1:0d,extra2:0d,chi2ndf:0d])
    Hit h=new HitReader(e,geometry,false,cuts,t0,t2d,tot,table([gainCorr:1.2d])).get_AHDCHits().get(0)
    h.setTrackId(7);h.setResidual(-0.25d);h.setResidual_LR(0.125d)
    e.appendBank(new org.jlab.rec.ahdc.Banks.RecoBankWriter().fillAHDCHitsBank(e,new ArrayList<Hit>([h])))
    def bank=e.getBank('AHDC::hits')
    Hit z=new HitReader(e,geometry,false,cuts,t0,t2d,tot,table([gainCorr:0d])).get_AHDCHits().get(0)
    Map actual=[calibrated_time:h.time,raw_adc:h.rawADC,calibrated_adc:h.ADC,calibrated_tot:h.toT,
      source_row_id:h.id,zero_gain_adc:z.ADC,stored_id:bank.getShort('id',0),stored_trackid:bank.getInt('trackid',0),
      stored_adc:bank.getInt('adc',0),stored_time:bank.getDouble('time',0),
      stored_residual:bank.getDouble('residual',0),stored_residual_lr:bank.getDouble('residual_LR',0)]
    Map expected=[calibrated_time:37d,raw_adc:1000d,calibrated_adc:1200d,calibrated_tot:200d,source_row_id:1,
      zero_gain_adc:1000d,stored_id:1,stored_trackid:7,stored_adc:1200,stored_time:37d,stored_residual:-0.25d,stored_residual_lr:0.125d]
    [contract_pass:actual==expected,expected:expected,observed:actual]
}
Map origins=[:]
[TrackProjector,ModeAHDC,HitReader].each{Class k->
    String resource=k.name.replace('.','/')+'.class'
    origins[k.name]=[code_source:k.protectionDomain.codeSource.location.toString(),
      class_sha256:sha(k.classLoader.getResourceAsStream(resource).bytes)]
}
boolean success=checks.every{it.status in ['CORRECTION_PASS','BASELINE_DEFECT_REPRODUCED','CONTROL_PASS']}
Map report=[mode:args[1],java:System.getProperty('java.version'),scope:'Synthetic fixtures; no farm HIPO execution.',
  all_expected_results:success,class_origins:origins,checks:checks]
def jsonSafe
jsonSafe={Object value ->
    if(value instanceof Map)return value.collectEntries{k,v->[(k):jsonSafe(v)]}
    if(value instanceof Collection)return value.collect{jsonSafe(it)}
    if(value instanceof Number && !Double.isFinite(value.doubleValue()))return value.toString()
    value
}
resultFile.parentFile.mkdirs();resultFile.text=JsonOutput.prettyPrint(JsonOutput.toJson(jsonSafe(report)))+'\n'
if(!success)System.exit(2)
