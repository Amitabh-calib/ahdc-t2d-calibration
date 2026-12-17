/* Wire-only ADC skim: retain every requested source record, including empty records.
 * AHDC::wf is omitted so reconstruction uses the already decoded, filtered ADC rows.
 * Retained ADC field bits, including the archived windex value, are never rewritten.
 */
import groovy.json.JsonOutput
import groovy.json.JsonSlurper
import groovy.transform.CompileStatic
import java.nio.ByteBuffer
import java.nio.charset.StandardCharsets
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import java.security.MessageDigest
import java.time.LocalDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.zip.GZIPInputStream
import java.util.zip.GZIPOutputStream
import org.jlab.ccdb.CCDB
import org.jlab.ccdb.Assignment
import org.jlab.io.base.DataEvent
import org.jlab.io.hipo.HipoDataEvent
import org.jlab.jnp.hipo4.data.Bank
import org.jlab.jnp.hipo4.data.Event
import org.jlab.jnp.hipo4.data.Schema
import org.jlab.jnp.hipo4.data.SchemaFactory
import org.jlab.jnp.hipo4.io.HipoReader
import org.jlab.jnp.hipo4.io.HipoWriter
import org.jlab.rec.ahdc.Hit.Hit
import org.jlab.rec.ahdc.Hit.HitReader
import org.jlab.rec.ahdc.Banks.RecoBankWriter
import org.jlab.detector.calib.utils.DatabaseConstantProvider
import org.jlab.geom.detector.alert.AHDC.AlertDCFactory
import org.jlab.geom.detector.alert.AHDC.AlertDCDetector
import org.jlab.utils.groups.IndexedTable

@CompileStatic
class SkimRows {
    static String fileSha(File file){
        MessageDigest digest=MessageDigest.getInstance('SHA-256')
        file.withInputStream{stream->byte[] bytes=new byte[8388608];int length
            while((length=stream.read(bytes))!=-1)digest.update(bytes,0,length)}
        return digest.digest().encodeHex().toString()
    }
    static void need(boolean ok,String message) { if(!ok)throw new IllegalStateException(message) }
    static int calibratedADC(int raw,double gain) {
        need(Double.isFinite(gain),'Nonfinite ADC gain; no integer conversion or finite replacement')
        double v=gain==0.0d?(double)raw:((double)raw)*gain
        need(Double.isFinite(v),'Nonfinite calibrated ADC; no integer conversion or finite replacement')
        need(v>=(double)Integer.MIN_VALUE && v<=(double)Integer.MAX_VALUE,'Calibrated ADC out of integer range; no saturation')
        return (int)v // Native RecoBankWriter representation of AHDC::hits.adc.
    }
    static byte[] payload(Event e) {
        int n=e.getEventBufferSize();ByteBuffer b=e.getEventBuffer().duplicate()
        need(n>=16 && n<=b.capacity(),'Invalid native event length')
        byte[] out=new byte[n];b.position(0);b.limit(n);b.get(out);return out
    }
    static Bank copyRows(Bank source,int[] selected,int count) {
        Schema s=source.getSchema();Bank target=new Bank(s,count)
        for(int c=0;c<s.getElements();c++) {
            String name=s.getElementName(c);int type=s.getType(name)
            for(int j=0;j<count;j++) {
                int i=selected[j]
                switch(type) {
                    case 1:target.putByte(name,j,source.getByte(name,i));need(target.getByte(name,j)==source.getByte(name,i),'Raw byte changed');break
                    case 2:target.putShort(name,j,source.getShort(name,i));need(target.getShort(name,j)==source.getShort(name,i),'Raw short changed');break
                    case 3:target.putInt(name,j,source.getInt(name,i));need(target.getInt(name,j)==source.getInt(name,i),'Raw int changed');break
                    case 4:target.putFloat(name,j,source.getFloat(name,i));need(Float.floatToRawIntBits(target.getFloat(name,j))==Float.floatToRawIntBits(source.getFloat(name,i)),'Raw float bits changed');break
                    case 5:target.putDouble(name,j,source.getDouble(name,i));need(Double.doubleToRawLongBits(target.getDouble(name,j))==Double.doubleToRawLongBits(source.getDouble(name,i)),'Raw double bits changed');break
                    case 8:target.putLong(name,j,source.getLong(name,i));need(target.getLong(name,j)==source.getLong(name,i),'Raw long changed');break
                    default:throw new IllegalStateException('Unsupported field '+name+' type '+type)
                }
            }
        }
        return target
    }
    static void verifyRow(Bank source,int original,Bank output,int retained) {
        Schema s=source.getSchema()
        need(output!=null && retained>=0 && retained<output.getRows(),'Missing retained raw ADC row')
        for(int c=0;c<s.getElements();c++) {
            String name=s.getElementName(c);int type=s.getType(name);boolean same
            switch(type) {
                case 1:same=source.getByte(name,original)==output.getByte(name,retained);break
                case 2:same=source.getShort(name,original)==output.getShort(name,retained);break
                case 3:same=source.getInt(name,original)==output.getInt(name,retained);break
                case 4:same=Float.floatToRawIntBits(source.getFloat(name,original))==Float.floatToRawIntBits(output.getFloat(name,retained));break
                case 5:same=Double.doubleToRawLongBits(source.getDouble(name,original))==Double.doubleToRawLongBits(output.getDouble(name,retained));break
                case 8:same=source.getLong(name,original)==output.getLong(name,retained);break
                default:throw new IllegalStateException('Unsupported verification field '+name+' type '+type)
            }
            need(same,'Retained original ADC field changed: row '+original+' -> '+retained+', field '+name)
        }
    }
    static int[] select(Bank adc,double[] gains,boolean[] present,long[] before,long[] after) {
        int[] selected=new int[adc.getRows()+1];int kept=0
        for(int i=0;i<adc.getRows();i++) {
            int sector=adc.getByte('sector',i),layer=adc.getByte('layer',i),wire=adc.getShort('component',i)
            int key=layer*100+wire
            need(sector==1 && layer>=0 && layer<60 && wire>0 && wire<100 && present[key],
                'Missing native gain for raw row '+i+' key '+sector+':'+layer+':'+wire)
            before[layer]++
            int value=calibratedADC(adc.getInt('ADC',i),gains[key])
            if(value>500){selected[kept++]=i;after[layer]++}
        }
        selected[adc.getRows()]=kept;return selected
    }
}

class NativeSkim {
    static final String GAIN_TABLE='/calibration/alert/ahdc/gains'
    static final Map<Integer,Integer> WIRES=[11:47,21:56,22:56,31:72,32:72,41:87,42:87,51:99]
    static final List<String> RAW=['AHDC::adc','AHDC::wf','ATOF::tdc']
    static void need(boolean ok,String m){SkimRows.need(ok,m)}
    static void say(String s){println s;System.out.flush()}
    static String digest(byte[] b){MessageDigest.getInstance('SHA-256').digest(b).encodeHex().toString()}
    static void json(File f,Map m){File t=new File(f.path+'.tmp');t.setText(JsonOutput.prettyPrint(JsonOutput.toJson(m))+'\n','UTF-8');Files.move(t.toPath(),f.toPath(),StandardCopyOption.ATOMIC_MOVE,StandardCopyOption.REPLACE_EXISTING)}
    static PrintWriter gz(File f){need(!f.exists(),'Output exists: '+f);new PrintWriter(new BufferedWriter(new OutputStreamWriter(new GZIPOutputStream(new FileOutputStream(f),131072),StandardCharsets.UTF_8),131072))}
    static void row(PrintWriter w,List v){w.println(v.collect{it==null?'':it.toString()}.join('\t'))}
    static void flush(PrintWriter w){w.flush();need(!w.checkError(),'Evidence write failed')}
    static Bank bank(Event e,SchemaFactory sf,String n){if(!sf.hasSchema(n))return null;Bank b=new Bank(sf.getSchema(n));e.read(b);return b}
    static int rows(Bank b){b==null?0:b.getRows()}
    static boolean derived(String n){!RAW.contains(n) && (n.startsWith('AHDC::')||n.startsWith('ATOF::')||n.startsWith('ALERT::'))}
    static List<Schema> removedSchemas(SchemaFactory sf){sf.getSchemaList().findAll{it.getName()=='AHDC::wf'||derived(it.getName())}}
    static Map schemas(SchemaFactory sf){Map out=new TreeMap();for(Schema s:sf.getSchemaList()){List fields=[];for(int i=0;i<s.getElements();i++){String n=s.getElementName(i);fields.add([name:n,type:s.getType(n)])};out[s.getName()]=[group:s.getGroup(),item:s.getItem(),fields:fields]};out}
    static Map nativeApiEvidence(){
        Map classes=[:]
        for(Class type:[HitReader,RecoBankWriter,HipoDataEvent,HipoReader,HipoWriter,Event,Bank,Schema,SchemaFactory,CCDB,DatabaseConstantProvider,AlertDCFactory]){
            classes[type.name]=[origin:type.protectionDomain?.codeSource?.location?.toString(),implementation_version:type.getPackage()?.implementationVersion]
        }
        return [classes:classes,HitReader_constructors:HitReader.constructors.collect{it.toGenericString()},
            HitReader_methods:HitReader.declaredMethods.collect{it.toGenericString()}.sort(),
            RecoBankWriter_hit_methods:RecoBankWriter.methods.findAll{it.name=='fillAHDCHitsBank'}.collect{it.toGenericString()}]
    }
    static void checkNativeAPIs(){
        HitReader.class.getConstructor(DataEvent.class,AlertDCDetector.class,Boolean.TYPE,
            IndexedTable.class,IndexedTable.class,IndexedTable.class,IndexedTable.class,IndexedTable.class)
        HitReader.class.getMethod('get_AHDCHits')
        RecoBankWriter.class.getMethod('fillAHDCHitsBank',DataEvent.class,ArrayList.class)
        HipoDataEvent.class.getConstructor(Event.class,SchemaFactory.class)
        HipoReader.class.getMethod('getEvent',Event.class,Integer.TYPE)
        HipoWriter.class.getConstructor(SchemaFactory.class);HipoWriter.class.getMethod('addEvent',byte[].class)
        Event.class.getMethod('remove',Integer.TYPE,Integer.TYPE);Event.class.getMethod('initFrom',byte[].class)
    }
    static void checkSchemas(SchemaFactory sf){
        need(sf.hasSchema('AHDC::adc') && sf.hasSchema('RUN::config'),'Missing ADC or RUN schema')
        Schema s=sf.getSchema('AHDC::adc')
        for(def e:[sector:1,layer:1,component:2,ADC:3])need(s.hasEntry(e.key.toString()) && s.getType(e.key.toString())==e.value,'Unexpected raw field/type '+e.key)
        Schema r=sf.getSchema('RUN::config')
        for(def e:[run:3,event:3,timestamp:8])need(r.hasEntry(e.key.toString()) && r.getType(e.key.toString())==e.value,'Unexpected RUN field/type '+e.key)
        checkNativeAPIs()
    }
    static Map gains(Map q,File out){
        String connection='sqlite:///'+new File(q.database.toString()).canonicalPath
        need(System.getenv('CCDB_CONNECTION')==connection,'CCDB_CONNECTION must use the pinned reference SQLite')
        def instant=LocalDateTime.parse(q.timestamp.toString(),DateTimeFormatter.ofPattern('MM/dd/uuuu-HH:mm:ss')).atZone(ZoneId.of(q.timezone.toString())).toInstant()
        def provider=CCDB.createProvider(connection)
        double[] values=new double[6000];boolean[] present=new boolean[6000];List<Map> saved=[];List<String> columns=[]
        try{
            provider.connect();need(provider.isConnected(),'Native CCDB connection failed')
            provider.setDefaultRun(((Number)q.expected_run).intValue());provider.setDefaultVariation(q.variation.toString());provider.setDefaultDate(java.util.Date.from(instant))
            Assignment a=provider.getData(GAIN_TABLE);need(a!=null,'Native gains assignment missing')
            def cols=a.getTypeTable().getColumns();for(int i=0;i<a.getColumnCount();i++)columns.add(cols.get(i).getName())
            need(columns.containsAll(['sector','layer','component','gainCorr']),'Unexpected gain columns')
            Map data=[:];for(String c:columns)data[c]=a.getColumnValuesString(c)
            int n=data[columns[0]].size();need(n==576,'Expected 576 native wire gains')
            for(int i=0;i<n;i++){
                Map r=[:];for(String c:columns)r[c]=data[c][i]
                int sector=Integer.parseInt(r.sector),layer=Integer.parseInt(r.layer),wire=Integer.parseInt(r.component)
                need(sector==1 && WIRES.containsKey(layer) && wire>=1 && wire<=WIRES[layer],'Unexpected gain key '+r)
                int key=layer*100+wire;need(!present[key],'Duplicate native gain key')
                double gain=Double.parseDouble(r.gainCorr);need(Double.isFinite(gain),'Nonfinite native gain retained as failure: '+r)
                present[key]=true;values[key]=gain;saved.add(r)
            }
            for(int l:WIRES.keySet())for(int w=1;w<=WIRES[l];w++)need(present[l*100+w],'Missing gain row')
        }finally{provider.close()}
        new File(out,'ADC_Gains.csv').withWriter('UTF-8'){w->w.println(columns.join(','));for(Map r:saved)w.println(columns.collect{r[it]}.join(','))}
        json(new File(out,'Calibration.json'),[table:GAIN_TABLE,rows:saved.size(),database:q.database,run:q.expected_run,variation:q.variation,timestamp:q.timestamp,timezone:q.timezone,asof_epoch_ms:instant.toEpochMilli(),date_selection:'Native provider explicit Date; no date-parser fallback',gain_zero_behavior:'Native rule: raw ADC when gainCorr is zero',threshold:'Native integer calibrated ADC >500',calibration_written:false,production_gain_identity_claimed:false])
        return [values:values,present:present]
    }
    static Map transform(Event source,SchemaFactory sf,Map gain,List<Schema> removed,long[] before,long[] after){
        Bank adc=bank(source,sf,'AHDC::adc');int n=rows(adc)
        int[] chosen=n>0?SkimRows.select(adc,(double[])gain.values,(boolean[])gain.present,before,after):new int[1]
        int kept=chosen[n];Bank filtered=n>0?SkimRows.copyRows(adc,chosen,kept):null
        Event target=new Event();target.initFrom(SkimRows.payload(source))
        for(Schema s:removed)target.remove(s.getGroup(),s.getItem())
        need(rows(bank(target,sf,'AHDC::wf'))==0,'Waveform bank remains in ADC-only skim')
        Schema raw=sf.getSchema('AHDC::adc');target.remove(raw.getGroup(),raw.getItem())
        byte[] other=SkimRows.payload(target)
        if(kept>0)target.write(filtered)
        byte[] result=SkimRows.payload(target);target.remove(raw.getGroup(),raw.getItem())
        need(Arrays.equals(other,SkimRows.payload(target)),'Other event payload changed while adding filtered ADC')
        need(source.getEventTag()==target.getEventTag(),'Event tag changed')
        return [bytes:result,other_sha256:digest(other),input_rows:n,kept_rows:kept,selected:chosen,
            source_waveform_rows:rows(bank(source,sf,'AHDC::wf')),skim_waveform_rows:0]
    }
    static IndexedTable fixtureTable(Map data){
        IndexedTable t=new IndexedTable(3,data.keySet().collect{it+'/D'}.join(':'));t.addEntry(1,11,1)
        data.each{k,v->t.setDoubleValue(((Number)v).doubleValue(),k.toString(),1,11,1)};return t
    }
    static Map selfTest(SchemaFactory sf,File out,Map q){
        need(sf.hasSchema('AHDC::hits'),'Missing native hit schema')
        DatabaseConstantProvider cp=new DatabaseConstantProvider(22522,q.variation.toString(),q.timestamp.toString())
        def geometry
        try{geometry=new AlertDCFactory().createDetectorCLAS(cp)}finally{cp.disconnect()}
        IndexedTable cuts=fixtureTable([t_min:-10000d,t_max:10000d,tot_min:-10000d,tot_max:10000d,adc_min:-10000d,adc_max:10000d,ped_min:-10000d,ped_max:10000d])
        IndexedTable t0=fixtureTable([t0:0d]),tot=fixtureTable([totCorr:1d])
        IndexedTable t2d=fixtureTable([p1_int:0d,p1_slope:0.02d,p2_int:0d,p2_slope:0.02d,p3_int:0d,p3_slope:0.02d,t1_x0:100d,t1_width:10d,t2_x0:200d,t2_width:10d])
        List<Map> checks=[]
        for(List trial:[[500,1d,500],[501,1d,501],[1001,0.5d,500],[1002,0.5d,501],[501,0d,501],[334,1.5d,501],[500,-1d,-500]]){
            int raw=(int)trial[0];double gain=(double)trial[1]
            Event e=new Event();Bank adc=new Bank(sf.getSchema('AHDC::adc'),1)
            adc.putByte('sector',0,(byte)1);adc.putByte('layer',0,(byte)11);adc.putShort('component',0,(short)1);adc.putByte('order',0,(byte)0)
            adc.putInt('ADC',0,raw);adc.putFloat('leadingEdgeTime',0,100f);adc.putFloat('timeOverThreshold',0,400f);adc.putFloat('ped',0,300f);adc.putShort('wfType',0,(short)0);adc.putShort('windex',0,(short)-1);e.write(adc)
            HipoDataEvent event=new HipoDataEvent(e,sf)
            def hits=new HitReader(event,geometry,false,cuts,t0,t2d,tot,fixtureTable([gainCorr:gain])).get_AHDCHits()
            need(hits.size()==1,'Native ADC fixture hit count differs')
            int nativeADC=new RecoBankWriter().fillAHDCHitsBank(event,hits).getInt('adc',0)
            need(nativeADC==trial[2] && nativeADC==SkimRows.calibratedADC(raw,gain),'Native HitReader/writer ADC boundary mismatch')
            checks.add([raw:raw,gain:gain,native_adc:nativeADC,retained:nativeADC>500])
        }
        for(double bad:[Double.NaN,Double.POSITIVE_INFINITY,Double.NEGATIVE_INFINITY]){
            boolean rejected=false;try{SkimRows.calibratedADC(501,bad)}catch(IllegalStateException expected){rejected=true}
            need(rejected,'Nonfinite gain was converted')
        }
        Schema s=sf.getSchema('AHDC::adc');Bank adc=new Bank(s,4)
        for(int r=0;r<4;r++){adc.putByte('sector',r,(byte)1);adc.putByte('layer',r,(byte)11);adc.putShort('component',r,(short)1);adc.putInt('ADC',r,[500,501,501,800][r])}
        int floats=0
        for(int c=0;c<s.getElements();c++){
            String name=s.getElementName(c)
            if(s.getType(name)==4){adc.putFloat(name,0,0.0f);adc.putFloat(name,1,-0.0f);adc.putFloat(name,2,Float.intBitsToFloat(0x7fc01234));adc.putFloat(name,3,Float.POSITIVE_INFINITY);floats++}
        }
        double[] gg=new double[6000];boolean[] pp=new boolean[6000];gg[1101]=1d;pp[1101]=true
        List<Schema> removed=removedSchemas(sf)
        File f=new File(out,'Native_Fixture.hipo');need(!f.exists(),'Fixture output exists')
        HipoWriter writer=new HipoWriter(sf);writer.setCompressionType(2);writer.open(f.path)
        List<String> hashes=[];List<Integer> tags=[0,1,0,7]
        try{for(int i=0;i<4;i++){
            Event e=new Event();e.setEventTag(tags[i]);if(i==0){e.write(adc);e.write(new Bank(sf.getSchema('AHDC::hits'),1))}
            if(i==3){Bank failing=SkimRows.copyRows(adc,[0] as int[],1);e.write(failing);e.write(new Bank(sf.getSchema('AHDC::hits'),1))}
            if(sf.hasSchema('AHDC::wf') && (i==0 || i==3))e.write(new Bank(sf.getSchema('AHDC::wf'),i==0?4:1))
            Map changed=transform(e,sf,[values:gg,present:pp],removed,new long[60],new long[60]);if(i==0)need(changed.kept_rows==3,'Wrong fixture retained count')
            if(i==3)need(changed.input_rows==1 && changed.kept_rows==0,'All-failing wire fixture differs')
            byte[] bytes=(byte[])changed.bytes;hashes.add(digest(bytes));writer.addEvent(bytes)
        }}finally{writer.close()}
        HipoReader reader=new HipoReader();int seen=0
        try{reader.open(f.path);need(reader.getEventCount()==4,'Empty fixture event lost');while(reader.hasNext()){
            Event e=new Event();reader.nextEvent(e);need(seen<4 && e.getEventTag()==tags[seen] && digest(SkimRows.payload(e))==hashes[seen],'Fixture payload/tag/order changed')
            need(rows(bank(e,sf,'AHDC::hits'))==0,'Stale fixture bank retained')
            need(rows(bank(e,sf,'AHDC::wf'))==0,'Waveform fixture bank retained')
            Bank actual=bank(e,sf,'AHDC::adc')
            if(seen==0){need(rows(actual)==3,'Filtered fixture count differs');for(int j=0;j<3;j++)SkimRows.verifyRow(adc,j+1,actual,j)}
            else need(rows(actual)==0,'Zero-wire fixture contains a wire')
            seen++
        }}finally{reader.close()}
        need(seen==4,'Fixture readback incomplete')
        Map report=[status:'NATIVE_SELF_TEST_PASS',adc_boundary_checks:checks,actual_native_HitReader_and_writer_checked:true,nonfinite_casts_blocked:true,native_raw_float_fields_checked:floats,raw_NaN_Inf_signed_zero_preserved:true,ordered_empty_records_and_tags_preserved:true,stale_reconstruction_banks_removed:true,waveform_rows_removed:sf.hasSchema('AHDC::wf')?5:0,output_waveform_rows:0,fixture_records:4,event_selection_applied:false,track_selection_applied:false,individual_wire_rows_removed:true,all_event_records_preserved:true,all_failed_wires_leave_event_record:true,retained_original_rows_bitwise_verified:true,native_api:nativeApiEvidence(),fixture_is_not_detector_data:true,geometry:'Native ideal geometry only for synthetic ADC test; no production reconstruction',new_fits:0]
        json(new File(out,'Native_SelfTest.json'),report);return report
    }
    static int positiveRecordCount(Object value,String name){
        need(value instanceof Integer || value instanceof Long || value instanceof BigInteger,name+' must be an integer')
        BigInteger n=new BigInteger(value.toString())
        need(n.signum()>0 && n.compareTo(BigInteger.valueOf(Integer.MAX_VALUE))<=0,name+' must be in 1..2147483647')
        return n.intValue()
    }
    static void run(File request){
        Map q=(Map)new JsonSlurper().parse(request)
        for(String key:['selected_hits_tsv','expected_selected_hit_rows','selected_events_tsv','selected_tracks_tsv'])need(!q.containsKey(key),'Wire-only skim does not accept old track/event selection: '+key)
        int count=positiveRecordCount(q.records,'records'),total=positiveRecordCount(q.expected_source_records,'expected_source_records'),run=((Number)q.expected_run).intValue()
        need(count<=total && run==22522,'Wire-only skim requires a prefix no longer than the source and run22522')
        boolean prefix=count<total
        File source=new File(q.source.toString()),out=new File(q.output_dir.toString()),target=new File(q.output_hipo.toString())
        need(out.isDirectory(),'Results directory missing')
        need(source.isFile() && !Files.exists(target.toPath(),java.nio.file.LinkOption.NOFOLLOW_LINKS),'Source missing or output exists');need(source.length()==((Number)q.expected_source_bytes).longValue(),'Source byte count differs')
        need(target.parentFile.canonicalPath==out.canonicalPath && source.canonicalPath!=target.canonicalPath,'Staging HIPO must be inside its results directory and differ from input')
        HipoReader reader=new HipoReader();HipoWriter writer=null;boolean opened=false
        Map counts=[records:0L,input_adc_rows:0L,retained_adc_rows:0L,rejected_adc_rows:0L,empty_after_skim:0L,source_waveform_rows:0L,source_events_with_waveforms:0L,removed_waveform_rows:0L,output_waveform_rows:0L,source_events_with_adc:0L,metadata_records_without_valid_run:0L,source_zero_adc_records:0L,events_emptied_by_cut:0L,events_with_retained_adc:0L]
        PrintWriter events=null,mapping=null,issues=null;long[] before=new long[60],after=new long[60]
        try{
            reader.open(source.path);opened=true;SchemaFactory sf=reader.getSchemaFactory()
            need(reader.getEventCount()==total && count<=reader.getEventCount(),'Pinned source record count differs')
            checkSchemas(sf);Map dictionary=schemas(sf);List<Schema> removed=removedSchemas(sf)
            Map gain=gains(q,out);selfTest(sf,out,q)
            json(new File(out,'Check.json'),[status:'NATIVE_PREFLIGHT_PASS',source_record_count:reader.getEventCount(),source_total_records:total,records_requested:count,source_record_start:0,source_record_end_exclusive:count,source_prefix_selection_applied:prefix,event_content_cut_applied:false,source_dictionary:dictionary,removed_derived_banks:removed.findAll{derived(it.getName())}.collect{it.getName()},raw_banks_preserved:['ATOF::tdc'],filtered_raw_bank:'AHDC::adc',waveform_bank_omitted:'AHDC::wf',retained_adc_fields_unchanged:true,retained_windex_policy:'Archived source value preserved; no waveform bank is supplied to reconstruction',calibrated_adc_comparison:'>',calibrated_adc_threshold:500,event_selection_applied:false,track_selection_applied:false,native_api:nativeApiEvidence(),java:System.getProperty('java.version'),groovy:GroovySystem.version])
            say('PREFLIGHT PASS: 576 native ADC gains; native ADC boundary and HIPO readback.')
            say('SOURCE WINDOW: first '+count+' / '+total+' source event records; every record in this prefix will be retained.')
            events=gz(new File(out,'Events.tsv.gz'));mapping=gz(new File(out,'ADC_Row_Map.tsv.gz'));issues=gz(new File(out,'Metadata_Issues.tsv.gz'))
            row(events,['source_record_0based','run','event','timestamp','tag','input_adc_rows','kept_adc_rows','source_event_sha256','skim_event_sha256','other_banks_sha256','source_waveform_rows','skim_waveform_rows'])
            row(mapping,['source_record_0based','original_adc_rows','retained_adc_rows','retained_original_rows_0based_in_output_order'])
            row(issues,['source_record_0based','RUN_rows','run','ADC_rows','action'])
            writer=new HipoWriter(sf);writer.setCompressionType(2);writer.open(target.path)
            for(int ordinal=0;ordinal<count;ordinal++){
                need(reader.hasNext(),'Source ended before requested window');Event e=new Event();reader.nextEvent(e)
                Bank adc=bank(e,sf,'AHDC::adc'),rb=bank(e,sf,'RUN::config')
                need(rows(bank(e,sf,'MC::Particle'))==0,'Simulation input is not covered by data ADC gains')
                Integer eventRun=rows(rb)==1?rb.getInt('run',0):null
                if(rows(rb)!=1 || eventRun!=run){row(issues,[ordinal,rows(rb),eventRun,rows(adc),rows(adc)==0?'PRESERVED_METADATA_RECORD':'CALIBRATION_IDENTITY_FAILURE']);flush(issues);counts.metadata_records_without_valid_run++;need(rows(adc)==0,'Raw ADC without expected unambiguous run at source record '+ordinal)}
                byte[] original=SkimRows.payload(e);Map changed
                try{changed=transform(e,sf,gain,removed,before,after)}catch(Throwable problem){throw new IllegalStateException('Source record '+ordinal+': '+problem.toString(),problem)}
                byte[] output=(byte[])changed.bytes;writer.addEvent(output)
                row(events,[ordinal,eventRun,rows(rb)==1?rb.getInt('event',0):null,rows(rb)==1?rb.getLong('timestamp',0):null,e.getEventTag(),changed.input_rows,changed.kept_rows,digest(original),digest(output),changed.other_sha256,changed.source_waveform_rows,changed.skim_waveform_rows])
                int[] ids=(int[])changed.selected;StringBuilder list=new StringBuilder()
                for(int k=0;k<(int)changed.kept_rows;k++){if(k>0)list.append(',');list.append(ids[k])}
                row(mapping,[ordinal,changed.input_rows,changed.kept_rows,list.toString()])
                counts.records++;counts.input_adc_rows+=changed.input_rows;counts.retained_adc_rows+=changed.kept_rows;counts.rejected_adc_rows+=(changed.input_rows-changed.kept_rows)
                counts.source_waveform_rows+=changed.source_waveform_rows;counts.removed_waveform_rows+=changed.source_waveform_rows
                if(changed.source_waveform_rows>0)counts.source_events_with_waveforms++
                if(changed.kept_rows==0)counts.empty_after_skim++;else counts.events_with_retained_adc++
                if(changed.input_rows>0){counts.source_events_with_adc++;if(changed.kept_rows==0)counts.events_emptied_by_cut++}
                else counts.source_zero_adc_records++
                if((ordinal+1)%10000==0 || ordinal+1==count){flush(events);flush(mapping);flush(issues);say('PREFIX SKIM '+(ordinal+1)+' / '+count+' selected source records (full source '+total+'); raw wires kept '+counts.retained_adc_rows+' / '+counts.input_adc_rows+'; waveform rows omitted '+counts.removed_waveform_rows)}
            }
            need(reader.hasNext()==prefix,'Source remainder does not match the requested prefix boundary')
            writer.close();writer=null;reader.close();opened=false
            flush(events);events.close();events=null;flush(mapping);mapping.close();mapping=null;flush(issues);issues.close();issues=null
            HipoReader back=new HipoReader(),originalReader=new HipoReader();int seen=0;long readRows=0,sourceRows=0,sourceWaveformRows=0
            BufferedReader audit=new BufferedReader(new InputStreamReader(new GZIPInputStream(new FileInputStream(new File(out,'Events.tsv.gz'))),StandardCharsets.UTF_8))
            BufferedReader rowMap=new BufferedReader(new InputStreamReader(new GZIPInputStream(new FileInputStream(new File(out,'ADC_Row_Map.tsv.gz'))),StandardCharsets.UTF_8))
            need(audit.readLine()=='source_record_0based\trun\tevent\ttimestamp\ttag\tinput_adc_rows\tkept_adc_rows\tsource_event_sha256\tskim_event_sha256\tother_banks_sha256\tsource_waveform_rows\tskim_waveform_rows','Unexpected event audit header')
            need(rowMap.readLine()=='source_record_0based\toriginal_adc_rows\tretained_adc_rows\tretained_original_rows_0based_in_output_order','Unexpected raw-row map header')
            try{
                back.open(target.path);originalReader.open(source.path)
                need(back.getEventCount()==count && originalReader.getEventCount()==total && schemas(back.getSchemaFactory())==dictionary && schemas(originalReader.getSchemaFactory())==dictionary,'Readback source/output count or dictionary differs')
                while(back.hasNext()){
                    need(originalReader.hasNext() && seen<count,'Output has an extra event')
                    Event e=new Event(),originalEvent=new Event();back.nextEvent(e);originalReader.nextEvent(originalEvent)
                    String line=audit.readLine(),mapLine=rowMap.readLine();need(line!=null && mapLine!=null,'Missing readback audit record')
                    String[] p=line.split('\t',-1),m=mapLine.split('\t',-1)
                    need(p.length==12 && m.length==4,'Malformed readback audit row')
                    need(Integer.parseInt(p[0])==seen && Integer.parseInt(m[0])==seen && Integer.parseInt(p[4])==e.getEventTag() && e.getEventTag()==originalEvent.getEventTag(),'Readback order/tag mismatch')
                    need(digest(SkimRows.payload(originalEvent))==p[7],'Original source event changed at '+seen)
                    need(digest(SkimRows.payload(e))==p[8],'Readback full event payload mismatch at '+seen)
                    Bank adc=bank(e,sf,'AHDC::adc'),originalADC=bank(originalEvent,sf,'AHDC::adc'),rb=bank(originalEvent,sf,'RUN::config')
                    int originalWaveforms=rows(bank(originalEvent,sf,'AHDC::wf')),outputWaveforms=rows(bank(e,sf,'AHDC::wf'))
                    need(originalWaveforms==Integer.parseInt(p[10]) && outputWaveforms==0 && Integer.parseInt(p[11])==0,'Readback waveform omission differs')
                    sourceWaveformRows+=originalWaveforms
                    Integer eventRun=rows(rb)==1?rb.getInt('run',0):null
                    need(p[1]==(eventRun==null?'':eventRun.toString()) && p[2]==(rows(rb)==1?rb.getInt('event',0).toString():'') && p[3]==(rows(rb)==1?rb.getLong('timestamp',0).toString():''),'Run/event/timestamp audit differs')
                    need(rows(originalADC)==Integer.parseInt(p[5]) && rows(originalADC)==Integer.parseInt(m[1]) && rows(adc)==Integer.parseInt(p[6]) && rows(adc)==Integer.parseInt(m[2]),'Readback raw ADC count mismatch')
                    int kept=0;StringBuilder expectedMap=new StringBuilder()
                    for(int i=0;i<rows(originalADC);i++){
                        int sector=originalADC.getByte('sector',i),layer=originalADC.getByte('layer',i),component=originalADC.getShort('component',i),key=100*layer+component
                        need(sector==1 && WIRES.containsKey(layer) && component>=1 && component<=WIRES[layer] && ((boolean[])gain.present)[key],'Original readback gain key missing')
                        int value=SkimRows.calibratedADC(originalADC.getInt('ADC',i),((double[])gain.values)[key])
                        if(value>500){
                            SkimRows.verifyRow(originalADC,i,adc,kept)
                            if(kept>0)expectedMap.append(',');expectedMap.append(i);kept++
                        }
                    }
                    need(kept==rows(adc) && expectedMap.toString()==m[3],'Output rows differ from independently checked original-wire selection')
                    for(Schema s:removed){need(!e.hasBank(s),'Excluded waveform or stale reconstructed bank remains: '+s.getName());originalEvent.remove(s.getGroup(),s.getItem())}
                    Schema raw=sf.getSchema('AHDC::adc');e.remove(raw.getGroup(),raw.getItem());originalEvent.remove(raw.getGroup(),raw.getItem())
                    byte[] other=SkimRows.payload(e)
                    need(digest(other)==p[9] && Arrays.equals(other,SkimRows.payload(originalEvent)),'Non-target raw or other bank payload differs from original source')
                    readRows+=rows(adc);sourceRows+=rows(originalADC);seen++
                    if(seen%10000==0 || seen==count)say('PREFIX READBACK '+seen+' / '+count+' source/output records (full source '+total+'); every retained row and non-target payload verified')
                }
                need(originalReader.hasNext()==prefix && audit.readLine()==null && rowMap.readLine()==null,'Source remainder or audit length differs from the requested prefix')
            }finally{back.close();originalReader.close();audit.close();rowMap.close()}
            need(seen==count && readRows==counts.retained_adc_rows && sourceRows==counts.input_adc_rows && sourceWaveformRows==counts.source_waveform_rows && sourceWaveformRows==counts.removed_waveform_rows,'Readback total differs')
            new File(out,'ADC_Rows_By_Layer.csv').withWriter('UTF-8'){w->w.println('packed_layer,superlayer,layer,raw_before,raw_retained,raw_rejected');for(int l:WIRES.keySet())w.println([l,(int)(l/10),l%10,before[l],after[l],before[l]-after[l]].join(','))}
            json(new File(out,'Skim.json'),[status:'NATIVE_SKIM_READBACK_PASS',records:count,readback_records:seen,counts:counts,
                source_record_start:0,source_record_end_exclusive:count,source_total_records:total,source_records_outside_window:total-count,source_prefix_selection_applied:prefix,event_content_cut_applied:false,staging_output_hipo:target.path,source_hipo:source.path,source_bytes:source.length(),skim_bytes:target.length(),skim_sha256:SkimRows.fileSha(target),
                selection_rule:'Use the first requested source event records; keep individual original AHDC rows with native calibrated integer ADC >500; retain every event record in that prefix',
                all_retained_adc_gt500:true,ordered_events_preserved:true,other_banks_unchanged:true,other_banks_scope:'Source payload excluding filtered AHDC::adc, omitted AHDC::wf and stale ALERT reconstruction banks',raw_nonALERT_payloads_preserved:true,
                retained_raw_values_bitwise_checked:true,retained_raw_row_bits_preserved:true,retained_row_selection_checked_against_original:true,source_output_paired_readback:true,source_output_paired_readback_pass:true,
                dictionary_unchanged:true,stale_reconstructed_banks_removed:true,stale_reconstruction_banks_removed:true,removed_derived_banks:removed.findAll{derived(it.getName())}.collect{it.getName()},
                waveform_bank_omitted:'AHDC::wf',waveform_rows_removed:sourceWaveformRows,output_waveform_rows:0,output_waveform_absence_verified:true,retained_windex_policy:'Archived source value preserved; no waveform bank is supplied to reconstruction',
                every_original_record_in_window_retained:true,zero_wire_event_records_retained:true,
                event_selection_applied:false,track_selection_applied:false,individual_wire_rows_removed:true,original_track_selection_required:false,
                nonfinite_replacements:0,total_adc_and_eight_layer_cuts_applied:false,time_and_residual_cuts_applied:false,
                raw_rejected_rows_recoverable:'Original source preserved; ADC_Row_Map.tsv.gz identifies each retained original row',
                new_fits:0,reconstruction_run:false,calibration_written:false,completed:java.time.Instant.now().toString()])
            say('NATIVE SKIM READBACK PASS: first '+count+' / '+total+' ordered source event records; every retained wire has calibrated ADC >500.')
        }catch(Throwable failure){json(new File(out,'Native_Failure.json'),[status:'FAILED_EVIDENCE_RETAINED',error:failure.toString(),counts:counts,native_api:nativeApiEvidence(),complete:false,nonfinite_replacements:0]);throw failure}
        finally{if(writer!=null)writer.close();if(opened)reader.close();for(PrintWriter s:[events,mapping,issues])if(s!=null)s.close()}
    }
}
if(args.length!=1)throw new IllegalArgumentException('Usage: groovy Skim.groovy Request.json')
NativeSkim.run(new File(args[0]))
