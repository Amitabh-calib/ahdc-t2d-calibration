/* Fresh Test6 I/O and reconstruction driver.
 * Detector calculations are performed only by official engines; the corrected
 * JVM shadows explicitly listed source classes. No event is removed or repaired
 * by this driver, and no old event-position mapping is read.
 */
import groovy.json.JsonOutput
import groovy.json.JsonSlurper
import java.nio.ByteBuffer
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import java.security.MessageDigest
import java.util.zip.GZIPInputStream
import java.util.zip.GZIPOutputStream
import org.jlab.clara.engine.EngineData
import org.jlab.clara.engine.EngineDataType
import org.jlab.clas.reco.ReconstructionEngine
import org.jlab.clas.swimtools.MagFieldsEngine
import org.jlab.detector.calib.utils.DatabaseConstantProvider
import org.jlab.io.base.DataEvent
import org.jlab.io.hipo.HipoDataEvent
import org.jlab.jnp.hipo4.data.Bank
import org.jlab.jnp.hipo4.data.Event
import org.jlab.jnp.hipo4.data.Schema
import org.jlab.jnp.hipo4.data.SchemaFactory
import org.jlab.jnp.hipo4.io.HipoReader
import org.jlab.jnp.hipo4.io.HipoWriter
import org.jlab.service.atof.ATOFEngine
import org.jlab.service.ahdc.AHDCEngine
import org.jlab.service.alert.ALERTEngine
import org.jlab.utils.groups.IndexedTable

// Observe native initialization and return codes without substituting algorithms.
class ObservedFields extends MagFieldsEngine {
    boolean initialized=false; Throwable initError; Boolean returned
    boolean init(){try{initialized=super.init();return initialized}catch(Throwable t){initError=t;throw t}}
    boolean processDataEventUser(DataEvent e){returned=super.processDataEventUser(e);return returned}
}
class ObservedATOF extends ATOFEngine {
    boolean initialized=false; Throwable initError; Boolean returned
    boolean init(){try{initialized=super.init();return initialized}catch(Throwable t){initError=t;throw t}}
    boolean processDataEventUser(DataEvent e){returned=super.processDataEventUser(e);return returned}
}
class ObservedAHDC extends AHDCEngine {
    boolean initialized=false; Throwable initError; Boolean returned
    boolean init(){try{initialized=super.init();return initialized}catch(Throwable t){initError=t;throw t}}
    boolean processDataEventUser(DataEvent e){returned=super.processDataEventUser(e);return returned}
}
class ObservedALERT extends ALERTEngine {
    boolean initialized=false; Throwable initError; Boolean returned
    boolean init(){try{initialized=super.init();return initialized}catch(Throwable t){initError=t;throw t}}
    boolean processDataEventUser(DataEvent e){returned=super.processDataEventUser(e);return returned}
}

class Test6Native {
    static final Set<String> RAW=['AHDC::adc','AHDC::wf','ATOF::tdc'] as Set
    static final Map<String,Map<String,Integer>> TABLES=[
        MAGFIELDS:['/geometry/shifts/solenoid':3],
        ATOF:['/calibration/alert/atof/effective_velocity':3,'/calibration/alert/atof/time_walk':4,
              '/calibration/alert/atof/attenuation':3,'/calibration/alert/atof/time_offsets':4],
        AHDC:['/calibration/alert/ahdc/time_offsets':3,'/calibration/alert/ahdc/time_to_distance_wire':3,
              '/calibration/alert/ahdc/raw_hit_cuts':3,'/calibration/alert/ahdc/gains':3,
              '/calibration/alert/ahdc/time_over_threshold':3],
        ALERT:['/calibration/alert/ahdc/gains':3]
    ]
    static void need(boolean ok,String message){if(!ok)throw new IllegalStateException(message)}
    static void say(String message){println(java.time.Instant.now().toString()+'  '+message);System.out.flush()}
    static String hash(byte[] data){MessageDigest.getInstance('SHA-256').digest(data).encodeHex().toString()}
    static String fileHash(File f){
        MessageDigest md=MessageDigest.getInstance('SHA-256')
        f.withInputStream{s->byte[] b=new byte[1048576];int n;while((n=s.read(b))!=-1)md.update(b,0,n)}
        md.digest().encodeHex().toString()
    }
    static void json(File target,Object value){
        target.parentFile.mkdirs();File part=new File(target.path+'.partial')
        need(!part.exists(),'Refusing existing JSON staging file '+part)
        part.setText(JsonOutput.prettyPrint(JsonOutput.toJson(value))+'\n','UTF-8')
        Files.move(part.toPath(),target.toPath(),StandardCopyOption.ATOMIC_MOVE,StandardCopyOption.REPLACE_EXISTING)
    }
    static Map load(File f){(Map)new JsonSlurper().parse(f)}
    static byte[] bytes(Event e){
        int n=e.getEventBufferSize();ByteBuffer b=e.getEventBuffer().duplicate()
        need(n>=16&&n<=b.capacity(),'Invalid event length')
        byte[] a=new byte[n];b.position(0);b.limit(n);b.get(a);a
    }
    static Event copy(Event e){Event v=new Event();v.initFrom(bytes(e));v}
    static boolean derived(String name){!RAW.contains(name)&&(name.startsWith('AHDC::')||name.startsWith('ATOF::')||name.startsWith('ALERT::'))}
    static boolean mutable(String name){derived(name)||name=='COAT::config'}
    static void removeOutputs(Event e,SchemaFactory sf){for(Schema s:sf.getSchemaList())if(mutable(s.getName()))while(e.remove(s)){} }
    static byte[] protectedBytes(Event e,SchemaFactory sf){Event p=copy(e);removeOutputs(p,sf);bytes(p)}
    static Bank bank(Event e,SchemaFactory sf,String name){
        if(!sf.hasSchema(name))return null
        Bank b=new Bank(sf.getSchema(name));e.read(b);b
    }
    static int rows(Bank b){b==null?0:b.getRows()}
    static Map shape(Schema s){
        [group:s.getGroup(),item:s.getItem(),fields:(0..<s.getElements()).collect{int i->String n=s.getElementName(i);[n,s.getType(n)]}]
    }
    static Map shapes(SchemaFactory sf){sf.getSchemaList().collectEntries{s->[s.getName(),shape(s)]}}
    static void insert(SchemaFactory sf,Schema s){
        need(!sf.hasSchema(s.getName())&&!sf.hasSchema(s.getGroup(),s.getItem()),'Dictionary collision '+s.getName())
        sf.addSchema(s.getCopy())
    }
    static SchemaFactory merged(SchemaFactory original,SchemaFactory runtime){
        for(String n:['RUN::config','AHDC::adc','AHDC::wf','ATOF::tdc','REC::Event','REC::Particle','MC::Particle']) {
            if(original.hasSchema(n))need(runtime.hasSchema(n)&&shape(original.getSchema(n))==shape(runtime.getSchema(n)),'Input schema incompatible with native engine: '+n)
        }
        SchemaFactory sf=new SchemaFactory()
        for(Schema s:original.getSchemaList())if(!mutable(s.getName()))insert(sf,s)
        for(Schema s:runtime.getSchemaList())if(mutable(s.getName()))insert(sf,s)
        for(String n:['RUN::config','AHDC::adc','AHDC::hits','AHDC::track','AHDC::kftrack','COAT::config'])need(sf.hasSchema(n),'Required schema absent '+n)
        sf
    }
    static Map identity(Event e,SchemaFactory sf,int expectedRun){
        Bank b=bank(e,sf,'RUN::config')
        need(rows(b)==1,'Each requested event must have exactly one RUN::config row')
        int r=b.getInt('run',0)
        need(r==0||r==expectedRun,'Unexpected nonzero run '+r)
        [run:r,event:b.getInt('event',0),timestamp:b.getLong('timestamp',0),tag:e.getEventTag(),mask:e.getEventMask()]
    }
    static Map inputAudit(Map q){
        File source=new File(q.input as String).canonicalFile,out=new File(q.output_dir as String)
        need(source.isFile(),'Input HIPO missing')
        long size=source.length(),modified=source.lastModified()
        int n=(q.events as Number).intValue(),run=(q.run as Number).intValue()
        need(n>0,'Event window must be positive')
        HipoReader reader=new HipoReader();Map<String,Integer> seen=new HashMap<>();Map runs=[:],tags=[:]
        MessageDigest ordered=MessageDigest.getInstance('SHA-256')
        long adcRows=0,wfRows=0;int duplicates=0,collisionCandidates=0
        long start=System.nanoTime()
        try{
            reader.open(source.path);need(n<=reader.getEventCount(),'Requested prefix exceeds input event count')
            SchemaFactory sf=reader.getSchemaFactory();Event event=new Event()
            say('FRESH PREFIX AUDIT '+n+' / '+reader.getEventCount()+' events; source is read only')
            for(int i=0;i<n;i++){
                need(reader.hasNext(),'Unexpected input end at '+i);reader.nextEvent(event)
                Map id=identity(event,sf,run);runs[id.run.toString()]=(runs[id.run.toString()]?:0)+1;tags[id.tag.toString()]=(tags[id.tag.toString()]?:0)+1
                byte[] payload=bytes(event);ordered.update(payload);String digest=hash(payload)
                Integer earlier=seen.putIfAbsent(digest,i)
                if(earlier!=null){
                    collisionCandidates++
                    // Random read occurs only after a repeated hash; restore the sequential reader afterwards.
                    HipoReader exact=new HipoReader()
                    try{exact.open(source.path);Event first=new Event();exact.getEvent(first,earlier)
                        if(Arrays.equals(payload,bytes(first))){duplicates++;say('DUPLICATE source ordinals '+earlier+' and '+i)}
                    }finally{exact.close()}
                }
                adcRows+=rows(bank(event,sf,'AHDC::adc'));wfRows+=rows(bank(event,sf,'AHDC::wf'))
                if((i+1)%10000==0||i+1==n)say('PREFIX '+(i+1)+' / '+n+'; '+String.format(Locale.ROOT,'%.1f',(System.nanoTime()-start)/1e9d)+' s')
            }
            String prefix=ordered.digest().encodeHex().toString()
            Map report=[status:duplicates==0&&collisionCandidates==0?'UNIQUE_PREFIX_VERIFIED':'PREFIX_REQUIRES_REVIEW',
                input:source.path,source_bytes:size,source_mtime_ms:modified,source_events:reader.getEventCount(),
                scanned_events:n,ordered_payload_sha256:prefix,hash_candidate_pairs:collisionCandidates,
                byte_identical_extra_copies:duplicates,run_counts:runs,event_tags:tags,raw_adc_rows:adcRows,waveform_rows:wfRows,
                digest_definition:'SHA256 of complete uncompressed event payloads concatenated in source order; compression/container records are excluded.',
                duplicate_definition:'Identical complete native event payload including event header, tag, mask and all banks.',
                old_event_mappings_used:false,events_removed:0,source_modified:false]
            json(new File(out,'Source_Identity.json'),report)
            need(size==source.length()&&modified==source.lastModified(),'Source changed during audit')
            need(duplicates==0&&collisionCandidates==0,'Repeated payload/hash candidate in requested prefix; no event is removed; inspect Source_Identity.json')
            if(q.expected_prefix_sha256)need(prefix==q.expected_prefix_sha256,'Current source prefix differs from the audited 400K reference')
            say('NO DUPLICATES: '+n+' source events, 0 repeated payload hashes; current prefix identity '+prefix)
            report
        }finally{reader.close()}
    }
    static Map exportTable(IndexedTable t,int dimensions,File path){
        need(t!=null&&t.getRowCount()>0,'Empty native calibration '+path.name)
        need(t.getList().getIndexSize()==dimensions,'Wrong table index count '+path.name)
        List names=t.getEntryMap().entrySet().sort{a,b->a.value<=>b.value}.collect{it.key.toString()}
        List columns=(0..<dimensions).collect{t.getColumnName(it)}+names
        path.withWriter('UTF-8'){w->
            w.println(columns.join('\t'))
            for(Long key:t.getList().getMap().keySet().sort()){
                List values=(0..<dimensions).collect{t.getList().getIndexGenerator().getIndex(key,it)}
                def row=t.getList().getMap().get(key)
                for(String name:names){Number v=row.getValue(t.getEntryMap().get(name));need(Double.isFinite(v.doubleValue()),'Nonfinite calibration '+path.name);values.add(v)}
                w.println(values.join('\t'))
            }
        }
        [file:path.name,rows:t.getRowCount(),indices:dimensions,columns:columns,sha256:fileHash(path)]
    }
    static void numericTableEquals(File expected,File actual,int dims){
        List<String> e=expected.readLines('UTF-8').findAll{!it.trim().isEmpty()&&!it.startsWith('#')}
        List<String> a=actual.readLines('UTF-8').findAll{!it.trim().isEmpty()&&!it.startsWith('#')}
        need(e.size()==a.size()&&e.size()>1,'Calibration row count differs '+actual.name)
        List eh=e[0].trim().split('\\s+').toList(),ah=a[0].trim().split('\\s+').toList()
        need(eh==ah,'Calibration columns differ '+actual.name)
        Map em=[:],am=[:]
        [e,a].eachWithIndex{lines,int group->Map m=group==0?em:am
            for(int i=1;i<lines.size();i++){
                List row=lines[i].trim().split('\\s+').toList();need(row.size()==eh.size(),'Malformed calibration '+actual.name)
                String key=row.take(dims).collect{new BigDecimal(it.toString()).intValueExact()}.join(':')
                need(!m.containsKey(key),'Duplicate calibration key');m[key]=row
            }
        }
        need(em.keySet()==am.keySet(),'Calibration keys differ')
        for(String key:em.keySet())for(int c=0;c<eh.size();c++){
            double x=Double.parseDouble(em[key][c]),y=Double.parseDouble(am[key][c])
            need(Double.isFinite(x)&&Double.isFinite(y)&&Math.abs(x-y)<=1e-11d*(1d+Math.max(Math.abs(x),Math.abs(y))),
                'Calibration differs '+actual.name+' '+key+' '+eh[c])
        }
    }
    static LinkedHashMap engines(Map q,File out){
        need(TimeZone.getDefault().ID=='America/New_York','JVM calibration timezone must be America/New_York')
        String connection='sqlite:///'+new File(q.database as String).canonicalPath
        need(System.getenv('CCDB_CONNECTION')==connection,'CCDB_CONNECTION must select the one private snapshot')
        LinkedHashMap engines=[MAGFIELDS:new ObservedFields(),ATOF:new ObservedATOF(),AHDC:new ObservedAHDC(),ALERT:new ObservedALERT()]
        File tables=new File(out,'Loaded_Tables');tables.mkdirs();Map inventory=[:],configuration=[:]
        engines.each{String label,ReconstructionEngine engine->
            Map cfg=[variation:q.variation.toString(),timestamp:(label=='AHDC'?q.ahdc_timestamp:q.production_timestamp).toString()]
            if(label=='MAGFIELDS')cfg.putAll([magfieldSolenoidMap:'Symm_solenoid_r601_phi1_z1201_13June2018.dat',magfieldTorusMap:'Full_torus_r251_phi181_z251_25Jan2021.dat'])
            if(label in ['AHDC','ALERT'])cfg.Mode='AI_GNN'
            EngineData data=new EngineData();data.setData(EngineDataType.JSON.mimeType(),JsonOutput.toJson(cfg));engine.configure(data)
            need(engine.initialized&&!engine.getFatal()&&engine.initError==null,'Native initialization failed '+label+': '+engine.initError)
            need(engine.getConfigMap()==cfg,'Configuration mismatch '+label)
            def manager=engine.getConstantsManager();need(manager.getVariation()==q.variation,'Variation mismatch '+label)
            TABLES[label].each{String name,int dims->
                IndexedTable t=manager.getConstants((q.run as Number).intValue(),name)
                need(manager.getRequestStatus()==0,'Native calibration request failed '+name)
                String filename=label+'_'+name.substring(1).replace('/','_')+'.tsv'
                inventory[label+':'+name]=exportTable(t,dims,new File(tables,filename))
                if(name=='/calibration/alert/ahdc/time_to_distance_wire'){
                    need(t.getRowCount()==576,'T2D must cover 576 wires')
                    for(Long key:t.getList().getMap().keySet()){
                        int[] idx=(0..<3).collect{t.getList().getIndexGenerator().getIndex(key,it)} as int[]
                        need(t.getDoubleValue('t2_width',idx)==10d,'Loaded t2_width differs from 10 ns')
                    }
                }
                if(name=='/calibration/alert/ahdc/time_offsets')need(t.getRowCount()==576,'T0 must cover576 wires')
            }
            configuration[label]=[native_class:engine.class.superclass.name,configuration:cfg]
        }
        DatabaseConstantProvider geometry=new DatabaseConstantProvider((q.run as Number).intValue(),'default')
        try{
            ['/geometry/alert/ahdc/layer_alignment':2,'/geometry/alert/ahdc/wire_alignment':3].each{String name,int dims->
                String filename='GEOMETRY_'+name.substring(1).replace('/','_')+'.tsv'
                inventory['GEOMETRY:'+name]=exportTable(geometry.readTable(name,dims),dims,new File(tables,filename))
            }
        }finally{geometry.disconnect()}
        need(inventory['AHDC:/calibration/alert/ahdc/gains'].sha256==inventory['ALERT:/calibration/alert/ahdc/gains'].sha256,'AHDC and ALERT loaded different gains')
        if(q.expected_t0_table)numericTableEquals(new File(q.expected_t0_table as String),new File(tables,'AHDC_calibration_alert_ahdc_time_offsets.tsv'),3)
        if(q.expected_t2d_table)numericTableEquals(new File(q.expected_t2d_table as String),new File(tables,'AHDC_calibration_alert_ahdc_time_to_distance_wire.tsv'),3)
        if(q.reference_tables){
            File ref=new File(q.reference_tables as String)
            inventory.each{k,info->File expected=new File(ref,info.file as String)
                need(expected.isFile()&&fileHash(expected)==info.sha256,'Arms loaded different calibration/geometry '+k)
            }
        }
        json(new File(out,'Engine_Context.json'),[CCDB_CONNECTION:connection,database_sha256:fileHash(new File(q.database as String)),
            configuration:configuration,tables:inventory,geometry_context:'native run/default/current lookup in frozen snapshot',
            raw_ADC_selection:'all original raw rows; only native engine cuts',new_T2D_fits:0,track_mode:'AI_GNN'])
        say('NATIVE CALIBRATION PASS: default T0, t2_width10ns, same private snapshot; native AI_GNN')
        engines
    }
    static Map origins(Map q){
        Map spec=load(new File(q.origin_spec as String));Map result=[:]
        spec.each{String name,Map expected->
            Class c=Class.forName(name,false,Test6Native.class.classLoader)
            byte[] data=c.getResourceAsStream('/'+name.replace('.','/')+'.class').withCloseable{it.readAllBytes()}
            String actual=hash(data)
            need(actual==expected.sha256,'Class bytes differ '+name)
            String location=c.protectionDomain.codeSource.location.toString()
            need(new File(new URI(location)).canonicalFile==new File(new URI(expected.origin as String)).canonicalFile,
                 'Class origin differs '+name+': '+location)
            result[name]=[sha256:actual,origin:location]
        }
        result
    }
    static Map cook(Map q){
        File source=new File(q.input as String).canonicalFile,out=new File(q.output_dir as String).canonicalFile
        File target=new File(q.output_hipo as String).canonicalFile,partial=new File(target.path+'.partial')
        need(source.isFile()&&out.isDirectory()&&target.parentFile==out&&source!=target&&!target.exists()&&!partial.exists(),'Unsafe/existing output or missing input')
        Map audit=load(new File(q.source_identity as String));int count=(q.events as Number).intValue()
        need(audit.status=='UNIQUE_PREFIX_VERIFIED'&&audit.scanned_events==count,'Fresh prefix audit missing or wrong count')
        need(source.path==audit.input&&source.length()==audit.source_bytes&&source.lastModified()==audit.source_mtime_ms,'Source file changed since fresh prefix audit')
        if(q.origin_spec)json(new File(out,'Class_Origins.json'),origins(q))
        HipoReader reader=new HipoReader();HipoWriter writer;int completed=0,current=-1;String phase='initialization',engineName=''
        int metadata=0;long hits=0,tracks=0;Map falseReturns=[:]
        MessageDigest sourceDigest=MessageDigest.getInstance('SHA-256'),outputDigest=MessageDigest.getInstance('SHA-256')
        try{
            reader.open(source.path);need(reader.getEventCount()==audit.source_events,'Source event count changed')
            SchemaFactory input=reader.getSchemaFactory(),runtime=new SchemaFactory();runtime.initFromDirectory(new File(q.runtime as String,'etc/bankdefs/hipo4').path)
            SchemaFactory sf=merged(input,runtime)
            json(new File(out,'Dictionaries.json'),[input:shapes(input),output:shapes(sf),preserved_raw_and_other_schemas:true])
            LinkedHashMap services=engines(q,out)
            writer=new HipoWriter(sf);writer.setCompressionType(2);writer.open(partial.path)
            File indexFile=new File(out,'Event_Index.tsv.gz')
            new PrintWriter(new OutputStreamWriter(new GZIPOutputStream(new FileOutputStream(indexFile)),'UTF-8')).withCloseable{index->
                index.println('ordinal0\trun\tevent\ttimestamp\tmetadata\tadc_rows\thit_rows\tkf_rows\tsource_sha256\tprotected_sha256\toutput_sha256\tMAGFIELDS\tATOF\tAHDC\tALERT')
                phase='reconstruction'
                for(int i=0;i<count;i++){
                    current=i;engineName='';need(reader.hasNext(),'Input ended early');Event event=new Event();reader.nextEvent(event)
                    byte[] original=bytes(event);sourceDigest.update(original);Map id=identity(event,input,(q.run as Number).intValue())
                    byte[] protectedBefore=protectedBytes(event,input)
                    int adc=rows(bank(event,input,'AHDC::adc'))
                    Event working=copy(event);removeOutputs(working,input)
                    List codes=['METADATA','METADATA','METADATA','METADATA']
                    if(id.run==0){
                        // Metadata is copied intact, so its present mutable-bank schemas must also be compatible.
                        for(Schema schema:input.getSchemaList())if(mutable(schema.getName())&&event.hasBank(schema))
                            need(sf.hasSchema(schema.getName())&&shape(schema)==shape(sf.getSchema(schema.getName())),
                                 'Metadata bank cannot be preserved under a different schema at ordinal '+i+': '+schema.getName())
                        metadata++
                    }
                    else{
                        HipoDataEvent data=new HipoDataEvent(working,sf);codes=[]
                        services.each{String label,ReconstructionEngine engine->
                            engineName=label;engine.returned=null;engine.processDataEvent(data)
                            need(engine.returned!=null,'Native callback skipped '+label+' at ordinal '+i)
                            need(!engine.getFatal()&&engine.getConstantsManager().getRequestStatus()==0,'Native fatal/calibration failure '+label+' at ordinal '+i)
                            codes.add(engine.returned.toString());if(!engine.returned)falseReturns[label]=(falseReturns[label]?:0)+1
                        }
                        working=data.getHipoEvent()
                    }
                    // Metadata source records are kept exactly as they came in, including any metadata banks.
                    if(id.run==0)working=copy(event)
                    need(identity(working,sf,(q.run as Number).intValue())==id,'Run/event/timestamp/tag/mask changed at ordinal '+i)
                    need(Arrays.equals(protectedBefore,protectedBytes(working,sf)),'Raw or unrelated event payload changed at ordinal '+i)
                    int h=rows(bank(working,sf,'AHDC::hits')),k=rows(bank(working,sf,'AHDC::kftrack'))
                    hits+=h;tracks+=k;byte[] cooked=bytes(working);outputDigest.update(cooked)
                    writer.addEvent(cooked) // Native byte[] overload retains even header-only events.
                    index.println(([i,id.run,id.event,id.timestamp,id.run==0,adc,h,k,hash(original),hash(protectedBefore),hash(cooked)]+codes).join('\t'))
                    completed++
                    if(completed%1000==0||completed==count){index.flush();say((q.mode as String).toUpperCase()+' '+completed+' / '+count+'; hits '+hits+'; KF rows '+tracks)
                        json(new File(out,'Progress.json'),[phase:phase,mode:q.mode,events:completed,requested:count,source_ordinal0:i,AHDC_hits:hits,KF_rows:tracks,updated_utc:java.time.Instant.now().toString()])}
                }
                index.flush();need(!index.checkError(),'Failed to write event index')
            }
            writer.close();writer=null;reader.close()
            String observedSource=sourceDigest.digest().encodeHex().toString(),written=outputDigest.digest().encodeHex().toString()
            need(observedSource==audit.ordered_payload_sha256,'Source prefix changed during reconstruction')
            need(source.length()==audit.source_bytes&&source.lastModified()==audit.source_mtime_ms,'Input changed while cooking')
            phase='readback';engineName='';current=-1;HipoReader back=new HipoReader();MessageDigest reopened=MessageDigest.getInstance('SHA-256');int verified=0
            try{
                back.open(partial.path);need(back.getEventCount()==count,'Output event count differs')
                need(shapes(back.getSchemaFactory())==shapes(sf),'Output dictionary differs')
                new BufferedReader(new InputStreamReader(new GZIPInputStream(new FileInputStream(new File(out,'Event_Index.tsv.gz'))),'UTF-8')).withCloseable{index->
                    String header=index.readLine();need(header.startsWith('ordinal0\t'),'Index header missing')
                    Event e=new Event()
                    while(back.hasNext()){
                        current=verified;back.nextEvent(e);byte[] payload=bytes(e);String line=index.readLine();need(line!=null,'Missing event index row')
                        String[] fields=line.split('\t',-1);need(fields.length==15&&Integer.parseInt(fields[0])==verified&&fields[10]==hash(payload),'Reopened output event differs at '+verified)
                        reopened.update(payload);verified++
                        if(verified%10000==0||verified==count)say('READBACK '+q.mode+' '+verified+' / '+count)
                    }
                    need(index.readLine()==null,'Extra event index rows')
                }
            }finally{back.close()}
            need(verified==count&&reopened.digest().encodeHex().toString()==written,'Full output payload readback failed')
            Files.move(partial.toPath(),target.toPath(),StandardCopyOption.ATOMIC_MOVE)
            Map report=[status:'VERIFIED_RECOOK',mode:q.mode,output:target.path,output_bytes:target.length(),source:source.path,
                source_prefix_sha256:observedSource,output_payload_sha256:written,events:completed,readback_events:verified,
                metadata_events:metadata,AHDC_hit_rows:hits,AHDC_kftrack_rows:tracks,native_false_returns:falseReturns,
                untouched_payload_bytes_checked:true,nonfinite_replacements:0,events_removed:0,old_event_maps_used:false,
                duplicate_removal:false,new_T2D_fits:0,completed_utc:java.time.Instant.now().toString(),
                scope:'Reconstruction diagnostic. Native callback false is an outcome, not an exception. Remaining nonfinite values are retained.' ]
            json(new File(out,'Recook.json'),report);say('VERIFIED '+q.mode+' OUTPUT '+target.path);report
        }catch(Throwable t){
            json(new File(out,'Failure.json'),[status:'FAILED',mode:q.mode,phase:phase,source_ordinal0:current,source_position1:current+1,
                engine:engineName,completed_events:completed,error:t.toString(),stack:t.stackTrace.take(30)*.toString(),complete:false,
                note:'A partial HIPO is evidence only and is not a verified corrected output. No failed event is zero-filled or dropped.'])
            throw t
        }finally{if(writer!=null)writer.close();reader.close()}
    }
    static Map ioSelfTest(Map q){
        File out=new File(q.output_dir as String);out.mkdirs()
        SchemaFactory sf=new SchemaFactory();sf.initFromDirectory(new File(q.runtime as String,'etc/bankdefs/hipo4').path)
        Schema unknown=new Schema.SchemaBuilder('TEST6::private',32700,3).addEntry('value','D','opaque payload').build();sf.addSchema(unknown)
        Event e=new Event();e.setEventTag(21);e.setEventMask(13)
        Bank r=new Bank(sf.getSchema('RUN::config'),1);r.putInt('run',0,22522);r.putInt('event',0,7);r.putLong('timestamp',0,987654321L);e.write(r)
        Bank b=new Bank(unknown,3);b.putDouble('value',0,Double.longBitsToDouble(0x7ff8000000000042L));b.putDouble('value',1,Double.POSITIVE_INFINITY);b.putDouble('value',2,-0.0d);e.write(b)
        Bank adc=new Bank(sf.getSchema('AHDC::adc'),1);adc.putInt('ADC',0,700);e.write(adc)
        Bank hit=new Bank(sf.getSchema('AHDC::hits'),1);hit.putDouble('residual',0,Double.NaN);e.write(hit)
        byte[] protectedBefore=protectedBytes(e,sf);Event cleaned=copy(e);removeOutputs(cleaned,sf)
        need(Arrays.equals(protectedBefore,bytes(cleaned))&&!cleaned.hasBank(sf.getSchema('AHDC::hits')),'Old-output removal/protection failed')
        Event changed=copy(cleaned);Bank other=bank(changed,sf,'AHDC::adc');other.putInt('ADC',0,701);changed.remove(other.getSchema());changed.write(other)
        need(!Arrays.equals(protectedBefore,protectedBytes(changed,sf)),'Raw mutation was not detected')
        need(identity(cleaned,sf,22522).tag==21&&identity(cleaned,sf,22522).mask==13,'Tag/mask altered')
        HipoWriter w=new HipoWriter(sf);File f=new File(out,'IO_fixture.hipo');need(!f.exists(),'Self-test output exists');w.setCompressionType(2);w.open(f.path)
        Event empty=new Event();w.addEvent(bytes(empty));w.addEvent(bytes(e));w.addEvent(bytes(cleaned));w.close()
        HipoReader rr=new HipoReader();try{rr.open(f.path);need(rr.getEventCount()==3,'Empty event was lost')
            List<byte[]> expected=[bytes(empty),bytes(e),bytes(cleaned)];Event v=new Event()
            for(int i=0;i<3;i++){rr.nextEvent(v);need(Arrays.equals(expected[i],bytes(v)),'Native output round-trip differs '+i)}
        }finally{rr.close()}
        // Independent prefix-window fixture: the fifth event duplicates the second.
        // A scan of four must pass; a scan of five must reject it without removing anything.
        List<Event> fixture=[]
        for(int i=0;i<4;i++){
            Event v=copy(cleaned);Bank rc=bank(v,sf,'RUN::config')
            rc.putInt('run',0,i==0?0:22522);rc.putInt('event',0,100+i)
            v.remove(rc.getSchema());v.write(rc);fixture.add(v)
        }
        File input=new File(out,'Prefix_fixture.hipo');need(!input.exists(),'Fixture exists')
        HipoWriter fw=new HipoWriter(sf);fw.setCompressionType(2);fw.open(input.path)
        for(Event v:fixture)fw.addEvent(bytes(v));fw.addEvent(bytes(fixture[1]));fw.close()
        Map report=[all_passed:true,tag_mask_preserved:true,unknown_bank_preserved:true,NaN_payload_Inf_signed_zero_preserved:true,
            raw_mutation_detected:true,stale_output_removed:true,empty_event_preserved:true,native_byte_payload_roundtrip:true,
            prefix_fixture:input.path,unique_first_events:4,total_fixture_events:5]
        json(new File(out,'IO_Checks.json'),report);say('FRESH I/O CONTRACTS PASS');report
    }
}
if(args.length!=2)throw new IllegalArgumentException('Usage: NativeTask.groovy audit|cook|io-check Request.json')
Map request=Test6Native.load(new File(args[1]))
switch(args[0]){
    case 'audit':Test6Native.inputAudit(request);break
    case 'cook':Test6Native.cook(request);break
    case 'io-check':Test6Native.ioSelfTest(request);break
    case 'origin-check':Test6Native.json(new File(request.output_file as String),Test6Native.origins(request));break
    default:throw new IllegalArgumentException('Unknown native task')
}
