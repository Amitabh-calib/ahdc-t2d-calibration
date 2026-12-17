/* NativeFit_Test2 count export: one ordered read of the source HIPO file.
 * No HIPO is written; no fit, reconstruction, skim, or CCDB access is performed.
 * Request: source, output_dir, expected_records; optional expected_source_bytes,
 *          expected_run (default 22522), and check_only.
 * Native NaN/Infinity are exported as such. Missing/repeated RUN rows are recorded,
 * not substituted, repaired, or used to stop the source scan.
 * --self-test writes a separate synthetic HIPO solely to verify the native export.
 */
import groovy.json.JsonOutput
import groovy.json.JsonSlurper
import java.nio.ByteBuffer
import java.nio.charset.StandardCharsets
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import java.security.MessageDigest
import java.util.zip.GZIPOutputStream
import java.util.zip.GZIPInputStream
import org.jlab.jnp.hipo4.data.Bank
import org.jlab.jnp.hipo4.data.Event
import org.jlab.jnp.hipo4.data.Schema
import org.jlab.jnp.hipo4.data.SchemaFactory
import org.jlab.jnp.hipo4.io.HipoReader
import org.jlab.jnp.hipo4.io.HipoWriter

class NativeCountExport {
    static void need(boolean ok,String message) { if(!ok) throw new IllegalStateException(message) }
    static void say(String s) { println s; System.out.flush() }
    static String sha(byte[] b) { MessageDigest.getInstance('SHA-256').digest(b).encodeHex().toString() }
    static String fileSha(File f) {
        MessageDigest d=MessageDigest.getInstance('SHA-256')
        f.withInputStream { s -> byte[] b=new byte[1048576]; int n; while((n=s.read(b))!=-1) if(n>0)d.update(b,0,n) }
        d.digest().encodeHex().toString()
    }
    static void json(File target,Map data) {
        File tmp=new File(target.path+'.tmp')
        tmp.setText(JsonOutput.prettyPrint(JsonOutput.toJson(data))+'\n','UTF-8')
        Files.move(tmp.toPath(),target.toPath(),StandardCopyOption.ATOMIC_MOVE,StandardCopyOption.REPLACE_EXISTING)
    }
    static PrintWriter tsv(File f) {
        need(!f.exists(),'Refusing to overwrite '+f)
        new PrintWriter(new BufferedWriter(new OutputStreamWriter(
            new GZIPOutputStream(new FileOutputStream(f),131072),StandardCharsets.UTF_8),131072))
    }
    static void row(PrintWriter w,List values) {
        w.println(values.collect { it==null?'':it.toString() }.join('\t'))
    }
    static void flushAll(Map<String,PrintWriter> streams) {
        streams.each { name,w -> w.flush();need(!w.checkError(),'Write failed: '+name) }
    }
    static Object value(Bank b,String n,int r) {
        switch(b.getSchema().getType(n)) {
            case 1:return b.getByte(n,r)
            case 2:return b.getShort(n,r)
            case 3:return b.getInt(n,r)
            case 4:return b.getFloat(n,r)
            case 5:return b.getDouble(n,r)
            case 8:return b.getLong(n,r)
            default:throw new IllegalStateException('Unsupported numeric field '+b.getSchema().getName()+'.'+n)
        }
    }
    static Object optional(Bank b,String n,int r) { b.getSchema().hasEntry(n)?value(b,n,r):null }
    static Bank bank(Event e,SchemaFactory sf,String name) {
        if(!sf.hasSchema(name))return null
        Bank b=new Bank(sf.getSchema(name));e.read(b);return b
    }
    static int rows(Bank b) { b==null?0:b.getRows() }
    static List identity(Bank b) {
        rows(b)==1 ? [value(b,'run',0),value(b,'event',0),value(b,'timestamp',0)] : [null,null,null]
    }
    static byte[] payload(Event e) {
        int n=e.getEventBufferSize();ByteBuffer b=e.getEventBuffer().duplicate()
        need(n>=16 && n<=b.capacity(),'Invalid native event buffer length')
        byte[] result=new byte[n];b.position(0);b.limit(n);b.get(result);return result
    }
    static Map schemas(SchemaFactory sf) {
        Map result=new TreeMap()
        for(Schema s:sf.getSchemaList()) {
            List fields=[]
            for(int i=0;i<s.getElements();i++) {String n=s.getElementName(i);fields.add([name:n,type:s.getType(n)])}
            result[s.getName()]=[group:s.getGroup(),item:s.getItem(),fields:fields]
        }
        return result
    }
    static void required(SchemaFactory sf,String name,List fields) {
        need(sf.hasSchema(name),'Missing source schema '+name)
        Schema s=sf.getSchema(name)
        for(String n:fields) {
            need(s.hasEntry(n),'Missing source field '+name+'.'+n)
            need(s.getType(n) in [1,2,3,4,5,8],'Unsupported source field type '+name+'.'+n)
        }
    }
    static Map runtime() {
        Map jars=[:],classes=[:]
        for(Class c:[HipoReader,Event,Bank,Schema]) {
            File f=new File(c.protectionDomain.codeSource.location.toURI()).canonicalFile
            classes[c.name]=f.path
            if(f.isFile()&&!jars.containsKey(f.path))jars[f.path]=fileSha(f)
        }
        HipoReader.class.getMethod('getEventCount')
        HipoReader.class.getMethod('hasNext')
        HipoReader.class.getMethod('nextEvent',Event.class)
        Event.class.getMethod('getEventBufferSize')
        return [java:System.getProperty('java.version'),groovy:GroovySystem.version,
            CLAS12DIR:System.getenv('CLAS12DIR'),classes:classes,jars_sha256:jars]
    }
    static List rawLink(Bank hits,int h,Bank adc) {
        int id=((Number)value(hits,'id',h)).intValue(),r=id-1
        if(r<0||r>=rows(adc))return [null,null,'HIT_ID_OUT_OF_RAW_RANGE',null]
        int packed=10*((Number)value(hits,'superlayer',h)).intValue()+((Number)value(hits,'layer',h)).intValue()
        if(packed!=((Number)value(adc,'layer',r)).intValue() || value(hits,'wire',h)!=value(adc,'component',r))
            return [r,null,'WIRE_KEY_MISMATCH',optional(adc,'windex',r)]
        return [r,value(adc,'ADC',r),'ID_AND_WIRE_MATCH',optional(adc,'windex',r)]
    }
    static void increment(Map m,String key,long count=1L) {m[key]=((Number)(m[key]?:0L)).longValue()+count}
    static String metadataStatus(Bank run,int expectedRun) {
        if(rows(run)==0)return 'RUN_CONFIG_MISSING'
        if(rows(run)!=1)return 'RUN_CONFIG_REPEATED'
        int r=((Number)value(run,'run',0)).intValue()
        if(r==0)return 'RUN_ZERO'
        return r==expectedRun?'OK':'WRONG_RUN'
    }
    static void run(File requestFile) {
        Map q=(Map)new JsonSlurper().parse(requestFile)
        need(q.source && q.output_dir,'Request requires source and output_dir')
        Object expected=q.expected_records!=null?q.expected_records:q.records
        need(expected instanceof Number && ((Number)expected).longValue()>0,'Request requires positive expected_records')
        long nExpected=((Number)expected).longValue()
        int expectedRun=q.expected_run!=null?((Number)q.expected_run).intValue():22522
        File source=new File(q.source.toString()).canonicalFile,out=new File(q.output_dir.toString()).canonicalFile
        need(source.isFile()&&source.canRead(),'Missing/unreadable source HIPO: '+source)
        out.mkdirs();need(out.isDirectory(),'Cannot create output directory')
        if(q.expected_source_bytes!=null)need(source.length()==((Number)q.expected_source_bytes).longValue(),'Source byte count differs')
        long bytes=source.length(),mtime=source.lastModified()
        String initialSourceHash=fileSha(source)
        HipoReader reader=new HipoReader();boolean opened=false
        Map<String,PrintWriter> streams=[:]
        List<String> names=['Hits.tsv.gz','Tracks.tsv.gz','Events.tsv.gz','Metadata_Issues.tsv.gz']
        MessageDigest sourceDigest=MessageDigest.getInstance('SHA-256')
        Map counts=[source_records:0L,hit_rows:0L,kftrack_rows:0L,raw_adc_rows:0L,waveform_rows:0L,
            records_without_one_RUN_row:0L,records_with_no_hits:0L,
            nonfinite_hit_values:0L,nonfinite_track_values:0L,
            nonfinite_ordinary_residual_values:0L,nonfinite_fit_distance_values:0L]
        Map hitLinks=[:],tags=[:],metadata=[:],runCounts=[:]
        try {
            reader.open(source.path);opened=true;SchemaFactory sf=reader.getSchemaFactory()
            required(sf,'RUN::config',['run','event','timestamp'])
            required(sf,'AHDC::hits',['id','trackid','superlayer','layer','wire','adc','time','doca','residual'])
            required(sf,'AHDC::kftrack',['trackid','n_hits','sum_adc'])
            required(sf,'AHDC::adc',['sector','layer','component','order','ADC'])
            Map originalSchemas=schemas(sf)
            Map check=[status:'NATIVE_API_AND_SCHEMA_CHECK_PASS',records_expected:nExpected,source:source.path,
                source_bytes:bytes,source_mtime_ms:mtime,source_record_count:reader.getEventCount(),
                runtime:runtime(),source_schemas:originalSchemas,network_or_CCDB_access:false,
                operation:'read every source record in order; no HIPO write',
                adc_note:'AHDC::adc.ADC is raw peak ADC; AHDC::hits.adc is calibrated ADC; thresholds are not assumed equivalent.']
            need(((long)reader.getEventCount())==nExpected,'Source record count differs from expected_records')
            json(new File(out,'Check.json'),check)
            if(q.check_only==true) {say('CHECK PASS: native HIPO API, source schemas and complete source record count; no export.');return}
            for(String n:names)need(!new File(out,n).exists()&&!new File(out,n+'.partial').exists(),'Existing output or partial output: '+n)
            need(!new File(out,'Export.json').exists(),'Count export already completed in this directory')
            for(String n:names)streams[n]=tsv(new File(out,n+'.partial'))
            row(streams['Hits.tsv.gz'],['source_record','run','event','timestamp','hitrow','hit_id','trackid','superlayer','layer','wire','adc','time','doca','residual','distance','raw_adc_row_by_id','raw_ADC_by_id','raw_hit_link_status','raw_windex'])
            row(streams['Tracks.tsv.gz'],['source_record','run','event','timestamp','kfrow','id','n_hits','sum_adc','chi2','sum_residuals'])
            row(streams['Events.tsv.gz'],['source_record','run','event','timestamp','RUN_rows','event_tag','event_bytes','event_sha256','hit_rows','kftrack_rows','adc_rows','wf_rows','metadata_status'])
            row(streams['Metadata_Issues.tsv.gz'],['source_record','metadata_status','RUN_rows','RUN_row','run','event','timestamp','hit_rows','kftrack_rows','adc_rows','wf_rows'])
            for(long index=0L;index<nExpected;index++) {
                need(reader.hasNext(),'Source ended before expected complete scan; partial evidence retained')
                Event e=new Event();reader.nextEvent(e)
                byte[] raw=payload(e);String hash=sha(raw);sourceDigest.update(raw)
                Bank run=bank(e,sf,'RUN::config'),hits=bank(e,sf,'AHDC::hits'),tracks=bank(e,sf,'AHDC::kftrack')
                Bank adc=bank(e,sf,'AHDC::adc'),wf=bank(e,sf,'AHDC::wf');List ids=identity(run),prefix=[index]+ids
                String meta=metadataStatus(run,expectedRun);increment(metadata,meta)
                if(rows(run)!=1)increment(counts,'records_without_one_RUN_row')
                if(rows(run)==1)increment(runCounts,ids[0].toString())
                if(meta!='OK') {
                    if(rows(run)==0)row(streams['Metadata_Issues.tsv.gz'],[index,meta,0,null,null,null,null,rows(hits),rows(tracks),rows(adc),rows(wf)])
                    for(int r=0;r<rows(run);r++)row(streams['Metadata_Issues.tsv.gz'],[index,meta,rows(run),r,value(run,'run',r),value(run,'event',r),value(run,'timestamp',r),rows(hits),rows(tracks),rows(adc),rows(wf)])
                }
                if(rows(hits)==0)increment(counts,'records_with_no_hits')
                increment(tags,e.getEventTag().toString())
                for(int r=0;r<rows(hits);r++) {
                    List v=['id','trackid','superlayer','layer','wire','adc','time','doca','residual'].collect{value(hits,it,r)}
                    // Ordinary residual and doca come from this SAME reconstructed hit row.
                    double residual=((Number)v[8]).doubleValue()
                    double distance=((Number)v[7]).doubleValue()-residual
                    if(!Double.isFinite(residual))increment(counts,'nonfinite_ordinary_residual_values')
                    if(!Double.isFinite(distance))increment(counts,'nonfinite_fit_distance_values')
                    for(Object x:v+[distance])if(x instanceof Number&&!Double.isFinite(((Number)x).doubleValue()))increment(counts,'nonfinite_hit_values')
                    List link=rawLink(hits,r,adc);increment(hitLinks,link[2].toString())
                    row(streams['Hits.tsv.gz'],prefix+[r]+v+[distance]+link)
                }
                for(int r=0;r<rows(tracks);r++) {
                    List v=['trackid','n_hits','sum_adc','chi2','sum_residuals'].collect{optional(tracks,it,r)}
                    for(Object x:v)if(x instanceof Number&&!Double.isFinite(((Number)x).doubleValue()))increment(counts,'nonfinite_track_values')
                    row(streams['Tracks.tsv.gz'],prefix+[r]+v)
                }
                row(streams['Events.tsv.gz'],prefix+[rows(run),e.getEventTag(),raw.length,hash,rows(hits),rows(tracks),rows(adc),rows(wf),meta])
                increment(counts,'source_records');increment(counts,'hit_rows',rows(hits));increment(counts,'kftrack_rows',rows(tracks))
                increment(counts,'raw_adc_rows',rows(adc));increment(counts,'waveform_rows',rows(wf))
                if((index+1)%10000==0 || index+1==nExpected) {flushAll(streams);say('COUNT EXPORT '+(index+1)+' / '+nExpected+' source records; hits '+counts.hit_rows+'; tracks '+counts.kftrack_rows)}
            }
            need(!reader.hasNext(),'Source contains additional records after expected complete scan')
            need(schemas(sf)==originalSchemas,'Source schema dictionary changed during export')
            flushAll(streams);streams.values().each{it.close()};streams.clear();reader.close();opened=false
            String finalSourceHash=fileSha(source)
            need(source.length()==bytes&&finalSourceHash==initialSourceHash,'Original source content changed during reading')
            Map files=[:]
            for(String n:names) {
                File temp=new File(out,n+'.partial'),dest=new File(out,n)
                Files.move(temp.toPath(),dest.toPath(),StandardCopyOption.ATOMIC_MOVE)
                files[n]=[bytes:dest.length(),sha256:fileSha(dest)]
            }
            Map report=[status:'COUNT_EXPORT_COMPLETE',records_requested:nExpected,counts:counts,
                source:source.path,source_bytes:bytes,source_mtime_ms:mtime,source_sha256:finalSourceHash,
                source_record_start:0,source_record_end_exclusive:nExpected,ordered_event_payload_sha256:sourceDigest.digest().encodeHex().toString(),
                complete_source_read:true,source_schemas_unchanged:true,event_tags:tags,metadata_status_counts:metadata,unique_RUN_row_run_counts:runCounts,
                hit_raw_link_status_counts:hitLinks,files:files,source_read_only:true,HIPO_written:false,cut_applied_to_source:false,wire_skim_applied:false,
                new_fits:0,recook_run:false,calibration_written:false,nonfinite_replacements:0,
                fit_distance:'doca - residual',ordinary_residual_field:'AHDC::hits.residual',
                selection_validation_distance:'doca - residual',residual_and_doca_read_from_same_hit_row:true,
                metadata_note:'Every source ordinal is exported. Missing/repeated RUN rows have blank unambiguous identity and are listed in Metadata_Issues.tsv.gz; no invented run number or event ID.',
                hit_raw_link_rule:'id - 1 is checked against original ADC row and packed-layer/wire identity; unmatched values remain blank and counted.',
                adc_note:check.adc_note,completed:java.time.Instant.now().toString()]
            json(new File(out,'Export.json'),report)
            say('COUNT EXPORT COMPLETE: '+nExpected+' ordered source records read; source unchanged; selection counts are evaluated separately.')
        }catch(Throwable error) {
            try {json(new File(out,'Export_Failure.json'),[status:'FAILED_PARTIAL_EVIDENCE_RETAINED',error:error.toString(),counts:counts,completed:false])}
            catch(Throwable reportError) {error.addSuppressed(reportError)}
            throw error
        }finally {
            streams.values().each {it.close()}
            if(opened)reader.close()
        }
    }
    static void selfTest(File out) {
        need(!out.exists()||out.list().length==0,'Count self-test directory must be empty');out.mkdirs()
        SchemaFactory sf=new SchemaFactory();sf.initFromDirectory(System.getenv('CLAS12DIR')+'/etc/bankdefs/hipo4')
        required(sf,'AHDC::hits',['id','trackid','superlayer','layer','wire','adc','time','doca','residual'])
        need(sf.getSchema('AHDC::hits').getType('residual')==5,'Pinned AHDC ordinary residual must be a native double')
        Event event=new Event()
        Bank runBank=new Bank(sf.getSchema('RUN::config'),1)
        runBank.putInt('run',0,22522);runBank.putInt('event',0,731);runBank.putLong('timestamp',0,731000L);event.write(runBank)
        Bank adc=new Bank(sf.getSchema('AHDC::adc'),4)
        for(int r=0;r<4;r++){adc.putInt('ADC',r,1600+r)};event.write(adc)
        Bank hits=new Bank(sf.getSchema('AHDC::hits'),4)
        int[] identifiers=[7,2,12,5] as int[]
        double[] residuals=[-0.5d,0.5d,0.0d,Double.NaN] as double[]
        for(int r=0;r<4;r++){
            hits.putShort('id',r,(short)identifiers[r]);hits.putInt('trackid',r,4)
            hits.putByte('superlayer',r,(byte)1);hits.putByte('layer',r,(byte)1)
            hits.putInt('wire',r,31+r);hits.putInt('adc',r,1600+r)
            hits.putDouble('time',r,52.5d+r);hits.putDouble('doca',r,1.0d)
            hits.putDouble('residual',r,residuals[r])
        }
        event.write(hits)
        File input=new File(out,'Synthetic_Residual_Fields.hipo')
        HipoWriter writer=new HipoWriter(sf);writer.setCompressionType(2);writer.open(input.path);writer.addEvent(payload(event));writer.close()
        File export=new File(out,'Export'),request=new File(out,'Request.json')
        json(request,[source:input.canonicalPath,output_dir:export.canonicalPath,expected_records:1,expected_run:22522])
        run(request)
        BufferedReader reader=new BufferedReader(new InputStreamReader(new GZIPInputStream(new FileInputStream(new File(export,'Hits.tsv.gz'))),StandardCharsets.UTF_8))
        int seen=0
        try{
            List<String> header=Arrays.asList(reader.readLine().split('\t',-1));String line
            while((line=reader.readLine())!=null){
                List<String> values=Arrays.asList(line.split('\t',-1));need(values.size()==header.size(),'Self-test TSV column mismatch')
                Map row=[:];for(int k=0;k<header.size();k++)row[header[k]]=values[k]
                need(seen<4&&Integer.parseInt(row.hitrow)==seen&&Integer.parseInt(row.hit_id)==identifiers[seen],'Self-test hit-row identity changed')
                double ordinary=Double.parseDouble(row.residual),distance=Double.parseDouble(row.distance)
                if(seen==3)need(Double.isNaN(ordinary)&&Double.isNaN(distance),'Nonfinite ordinary residual was replaced')
                else need(ordinary==residuals[seen]&&distance==1.0d-residuals[seen],'Ordinary residual/fit distance used wrong field, row or sign')
                seen++
            }
        }finally{reader.close()}
        need(seen==4,'Synthetic export lost a hit row')
        json(new File(out,'Native_Export_SelfTest.json'),[status:'NATIVE_EXPORT_SELF_TEST_PASS',synthetic_only:true,rows:seen,
            distance:'doca - residual',same_hit_row_verified:true,nonsequential_hit_ids_verified:true,
            positive_and_negative_ordinary_residuals_verified:true,ordinary_zero_preserved_in_unselected_export:true,nonfinite_preserved:true,
            selection_applied:false,real_detector_reconstruction_run:false])
        say('NATIVE COUNT EXPORT SELF TEST PASS: ordinary residual, same hit row, subtraction; zero and nonfinite values retained in unselected export.')
    }
}
if(args.length==2&&args[0]=='--self-test')NativeCountExport.selfTest(new File(args[1]))
else if(args.length==1)NativeCountExport.run(new File(args[0]))
else throw new IllegalArgumentException('Usage: groovy Count.groovy request.json | --self-test OUTPUT_DIR')
