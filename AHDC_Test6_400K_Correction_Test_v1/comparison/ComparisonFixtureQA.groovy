/* New tiny native-written paired HIPO fixture; never reads detector data. */
import org.jlab.jnp.hipo4.data.Bank
import org.jlab.jnp.hipo4.data.Event
import org.jlab.jnp.hipo4.data.SchemaFactory
import org.jlab.jnp.hipo4.io.HipoWriter
import groovy.json.JsonSlurper
import groovy.json.JsonOutput
import java.util.zip.GZIPInputStream

if(args.length!=3)throw new IllegalArgumentException('Usage: ComparisonFixtureQA.groovy CompareRecooks.groovy official_schema_directory new_qa_directory')
File source=new File(args[0]).canonicalFile,qa=new File(args[2]).canonicalFile
if(qa.exists()||!qa.mkdirs())throw new IllegalStateException('Fresh output directory required')
GroovyClassLoader loader=new GroovyClassLoader(this.class.classLoader)
loader.parseClass(source)
Class comparison=loader.loadClass('RecookPairComparison')
SchemaFactory schemas=new SchemaFactory();schemas.initFromDirectory(new File(args[1]).canonicalPath)
def bank={String name,int rows->
    Bank b=new Bank(schemas.getSchema(name),rows)
    for(int i=0;i<b.schema.elements;i++)for(int r=0;r<rows;r++) {
        String f=b.schema.getElementName(i)
        if(b.schema.getType(f)==4)b.putFloat(f,r,1.0f)
        if(b.schema.getType(f)==5)b.putDouble(f,r,1.0d)
    }
    b
}
def make={String arm,int eventNumber,String fault->
    Event e=new Event();e.setEventTag(17);e.setEventMask(0x53)
    Bank run=bank('RUN::config',1)
    run.putInt('run',0,22522);run.putInt('event',0,7000+eventNumber)
    run.putLong('timestamp',0,900000000000L+eventNumber)
    if(fault=='metadata'&&eventNumber==1)run.putLong('timestamp',0,123L)
    e.write(run)
    if(eventNumber==2)return e
    boolean nativeArm=arm=='native'
    List<Integer> ids=eventNumber==1 ? (nativeArm ? [17] : [201]) : (nativeArm ? [1,2,3,4,4] : [101,102])
    Bank seed=bank('AHDC::track',ids.size()),kf=bank('AHDC::kftrack',ids.size())
    for(int r=0;r<ids.size();r++) {seed.putInt('trackid',r,ids[r]);kf.putInt('trackid',r,ids[r])}
    if(nativeArm&&eventNumber==0) {
        for(String f:['x','y','z','px','py','pz'])kf.putFloat(f,1,Float.NaN)
        kf.putFloat('chi2',2,Float.POSITIVE_INFINITY)
        kf.putFloat('atof_s1_x',0,Float.NEGATIVE_INFINITY)
    }
    if(nativeArm&&eventNumber==1)kf.putFloat('path',0,0.0f)
    e.write(seed);e.write(kf)
    // id, SL, layer, wire, trackid, residual, residual_LR
    List<List> values
    if(eventNumber==1)values=[[1,1,1,11,nativeArm?17:201,nativeArm?10.0d:12.0d,nativeArm?-10.0d:-12.0d]]
    else if(nativeArm)values=[
        [1,1,1,11,1,0.0d,0.0d],[2,2,1,12,1,-12.0d,12.0d],
        [3,2,2,13,2,Double.NaN,2.0d],[4,3,1,14,-1,3.0d,Double.POSITIVE_INFINITY],
        [5,3,2,15,1,4.0d,-4.0d],[6,4,1,16,3,6.0d,6.0d],
        [7,4,2,17,4,7.0d,7.0d],[8,5,1,18,1,8.0d,8.0d]]
    else values=[
        [1,1,1,11,101,0.0d,0.0d],[2,2,1,12,101,-10.0d,10.0d],
        [3,2,2,13,102,1.0d,1.0d],[4,3,1,14,101,-3.0d,-3.0d],
        [6,4,1,16,101,5.0d,5.0d],[7,4,2,17,101,6.0d,6.0d],
        [8,5,1,18,-1,9.0d,9.0d],[9,5,1,19,101,2.0d,2.0d]]
    if(fault=='duplicate_key'&&eventNumber==0)values.add(new ArrayList(values[0]))
    Bank hits=bank('AHDC::hits',values.size())
    for(int r=0;r<values.size();r++) {
        List v=values[r]
        hits.putShort('id',r,(short)v[0]);hits.putByte('superlayer',r,(byte)v[1]);hits.putByte('layer',r,(byte)v[2])
        hits.putInt('wire',r,(int)v[3]);hits.putInt('trackid',r,(int)v[4]);hits.putDouble('residual',r,(double)v[5]);hits.putDouble('residual_LR',r,(double)v[6])
    }
    e.write(hits)
    if(eventNumber==0) {
        Bank ato=bank('ATOF::hits',1),projection=bank('ALERT::projections',1)
        if(nativeArm){ato.putFloat('time',0,Float.NaN);projection.putFloat('l_at_bar',0,Float.POSITIVE_INFINITY)}
        e.write(ato);e.write(projection)
    }
    e
}
def write={String name,String arm,String fault->
    File file=new File(qa,name)
    HipoWriter writer=new HipoWriter();writer.schemaFactory.copy(schemas);writer.setCompressionType(1);writer.setMaxEvents(2)
    writer.open(file.path)
    for(int i=0;i<3;i++)writer.addEvent((Event)make(arm,i,fault))
    writer.close();file
}
File nativeFile=write('native.hipo','native',''),corrected=write('corrected.hipo','corrected','')
File results=new File(qa,'matched')
comparison.run(nativeFile,corrected,3L,results)
Map report=new JsonSlurper().parse(new File(results,'comparison.json'))
List<Map> assertions=[]
def equal={String label,Object actual,Object expected->
    boolean pass=actual==expected;assertions.add([test:label,pass:pass,actual:actual,expected:expected])
    if(!pass)throw new AssertionError(label+' actual='+actual+' expected='+expected)
}
def near={String label,double actual,double expected->
    boolean pass=Math.abs(actual-expected)<1e-10d;assertions.add([test:label,pass:pass,actual:actual,expected:expected])
    if(!pass)throw new AssertionError(label+' actual='+actual+' expected='+expected)
}
equal('Complete event count',report.events_compared,3)
equal('Native seed rows',report.native.track_counts['AHDC::track'].rows,6)
equal('Native KF rows',report.native.track_counts['AHDC::kftrack'].rows,6)
equal('Corrected KF rows',report.corrected.track_counts['AHDC::kftrack'].rows,3)
equal('Six-state NaN rows',report.native.track_counts['AHDC::kftrack'].rows_with_all_six_nonfinite_state,1)
equal('Nonfinite chi2 rows',report.native.track_counts['AHDC::kftrack'].rows_with_nonfinite_chi2,1)
equal('Zero paths counted',report.native.track_counts['AHDC::kftrack'].rows_with_path_zero,1)
equal('Ambiguous duplicate KF association',report.native.hit_association_counts.ambiguous_kf_id,1)
equal('All detector nonfinite cells',report.native.nonfinite_cells,12)
equal('ATOF NaN field',report.native.floating_fields['ATOF::hits.time'].nan,1)
equal('ALERT Infinity field',report.native.floating_fields['ALERT::projections.l_at_bar'].positive_infinity,1)
equal('Corrected finite floats',report.corrected.nonfinite_cells,0)
Map all=report.native.residual_statistics['all_hit_rows/residual/ALL']
equal('All residual rows retained',all.seen,9)
equal('Finite residual rows',all.finite,8)
equal('Zero residual retained',all.finite_zero,1)
equal('Residual NaN counted',all.nan,1)
near('Global mean retains outliers',all.mean as double,26.0d/8.0d)
near('Global RMS retains outliers',all.rms as double,Math.sqrt(418.0d/8.0d))
equal('Below display window',all.histogram_underflow,1)
equal('Right display endpoint overflows',all.histogram_overflow,1)
equal('Native associated finite KF subset',report.native.residual_statistics['associated_unique_finite_kf/residual/ALL'].finite,5)
equal('Common keys',report.pair_counts.common_hit_keys,8)
equal('Native-only key',report.pair_counts.native_only_hit_keys,1)
equal('Corrected-only key',report.pair_counts.corrected_only_hit_keys,1)
equal('Native-only eligible residual',report.pair_counts['residual/native_only_eligible_residual'],1)
equal('Corrected-only eligible residual',report.pair_counts['residual/corrected_only_eligible_residual'],1)
equal('Every eligible native residual accounted',report.eligible_residual_accounting.residual.native_total,5)
equal('Every eligible corrected residual accounted',report.eligible_residual_accounting.residual.corrected_total,8)
equal('Lost eligible common hit',report.pair_counts['residual/lost_eligible_residual'],1)
equal('Gained eligible common hits',report.pair_counts['residual/gained_eligible_residual'],4)
equal('Different arm track IDs still pair',report.pair_counts['residual/paired'],3)
Map delta=report.paired_residual_statistics['common_hits/corrected_minus_native/residual/ALL']
near('Paired difference mean',delta.mean as double,4.0d/3.0d)
near('Paired difference population SD',delta.population_stddev as double,Math.sqrt(8.0d/9.0d))
near('Paired difference RMS',delta.rms as double,Math.sqrt(8.0d/3.0d))
equal('Paired difference zero retained',delta.finite_zero,1)
equal('Exact left window edge included',report.paired_residual_statistics['common_hits/corrected/residual/ALL'].histogram_counts[0],1)
List<String> lines=[]
new GZIPInputStream(new FileInputStream(new File(results,'event_comparison.tsv.gz'))).withReader('UTF-8'){it.eachLine{line->lines.add(line)}}
equal('Event TSV has header plus all events',lines.size(),4)
equal('Fresh ordinal restarts hit key in next event',lines[2].split('\t')[0],'1')
equal('Exactly eight physical layer keys',report.native.residual_statistics.keySet().findAll{it.startsWith('all_hit_rows/residual/SL')}.size(),8)
for(String fault:['metadata','duplicate_key','count']) {
    File bad=fault=='count'?corrected:write(fault+'.hipo','corrected',fault)
    File target=new File(qa,'failure_'+fault)
    boolean failed=false
    try{comparison.run(nativeFile,bad,fault=='count'?4L:3L,target)}catch(Throwable ex){failed=true}
    equal(fault+' is rejected',failed,true)
    equal(fault+' has no COMPLETE marker',new File(target,'COMPLETE').exists(),false)
    equal(fault+' has failure evidence',new File(target,'FAILED.json').exists(),true)
}
def extreme=loader.loadClass('FiniteMoments').getDeclaredConstructor().newInstance()
for(double value:[0.0d,1.0e300d,-1.0e300d])extreme.add(value)
Map extremeReport=extreme.report()
equal('Large finite outliers remain counted',extremeReport.finite,3)
equal('Large opposite outliers do not overflow moments',extremeReport.numerical_moment_overflow,false)
near('Large-outlier Welford mean',extremeReport.mean as double,0.0d)
near('Large-outlier scaled RMS',((double)extremeReport.rms)/1.0e300d,Math.sqrt(2.0d/3.0d))
equal('Large outlier display underflow',extremeReport.histogram_underflow,1)
equal('Large outlier display overflow',extremeReport.histogram_overflow,1)
new File(qa,'QA.json').setText(JsonOutput.prettyPrint(JsonOutput.toJson([all_pass:true,assertions:assertions]))+'\n','UTF-8')
println('COMPARISON FIXTURE PASS | '+assertions.size()+' assertions | '+qa.path)
