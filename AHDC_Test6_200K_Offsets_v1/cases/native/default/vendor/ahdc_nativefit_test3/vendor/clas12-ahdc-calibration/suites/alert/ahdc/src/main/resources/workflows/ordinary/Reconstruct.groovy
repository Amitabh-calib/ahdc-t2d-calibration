/* Study-configured common baseline and branch recooks. Native reconstruction only; no calibration fitting.
 * Preserve all selected events and all non-ALERT payloads bit for bit, apart
 * from native COAT::config provenance. Reconstruction callbacks are observed,
 * never substituted. Native nonfinite values are never repaired.
 */
import groovy.json.JsonOutput
import groovy.json.JsonSlurper
import java.nio.ByteBuffer
import java.nio.charset.StandardCharsets
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import java.security.MessageDigest
import java.text.ParsePosition
import java.text.SimpleDateFormat
import java.time.LocalDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.time.format.ResolverStyle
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

// configure() in the native base class logs some init exceptions and continues.
// Observe the native return/exception explicitly; do not change native algorithms.
class RecookMagFields extends MagFieldsEngine {
    boolean initSucceeded=false; Throwable initFailure=null; Boolean lastAccepted=null
    boolean init(){try{initSucceeded=super.init();return initSucceeded}catch(Throwable t){initFailure=t;throw t}}
    boolean processDataEventUser(DataEvent e){lastAccepted=super.processDataEventUser(e);return lastAccepted}
}
class RecookATOF extends ATOFEngine {
    boolean initSucceeded=false; Throwable initFailure=null; Boolean lastAccepted=null
    boolean init(){try{initSucceeded=super.init();return initSucceeded}catch(Throwable t){initFailure=t;throw t}}
    boolean processDataEventUser(DataEvent e){lastAccepted=super.processDataEventUser(e);return lastAccepted}
}
class RecookAHDC extends AHDCEngine {
    boolean initSucceeded=false; Throwable initFailure=null; Boolean lastAccepted=null
    boolean init(){try{initSucceeded=super.init();return initSucceeded}catch(Throwable t){initFailure=t;throw t}}
    boolean processDataEventUser(DataEvent e){lastAccepted=super.processDataEventUser(e);return lastAccepted}
}
class RecookALERT extends ALERTEngine {
    boolean initSucceeded=false; Throwable initFailure=null; Boolean lastAccepted=null
    boolean init(){try{initSucceeded=super.init();return initSucceeded}catch(Throwable t){initFailure=t;throw t}}
    boolean processDataEventUser(DataEvent e){lastAccepted=super.processDataEventUser(e);return lastAccepted}
}

class NativeRecook {
    static final Set<String> RAW=['AHDC::adc','AHDC::wf','ATOF::tdc'] as Set
    static final List<String> IDS=['source_record','run','event','timestamp','selected_tracks','selected_hits','expected_adc_rows']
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
    static void say(String s){println s;System.out.flush()}
    static String sha(byte[] bytes){MessageDigest.getInstance('SHA-256').digest(bytes).encodeHex().toString()}
    static String fileSha(File file){
        MessageDigest digest=MessageDigest.getInstance('SHA-256')
        file.withInputStream{stream->byte[] bytes=new byte[8388608];int length
            while((length=stream.read(bytes))!=-1)digest.update(bytes,0,length)}
        return digest.digest().encodeHex().toString()
    }
    static void json(File target,Map data){
        target.parentFile.mkdirs();File temp=new File(target.path+'.tmp')
        temp.setText(JsonOutput.prettyPrint(JsonOutput.toJson(data))+'\n','UTF-8')
        Files.move(temp.toPath(),target.toPath(),StandardCopyOption.ATOMIC_MOVE,StandardCopyOption.REPLACE_EXISTING)
    }
    static byte[] payload(Event event){
        int length=event.getEventBufferSize();ByteBuffer buffer=event.getEventBuffer().duplicate()
        need(length>=16 && length<=buffer.capacity(),'Invalid native event length')
        byte[] bytes=new byte[length];buffer.position(0);buffer.limit(length);buffer.get(bytes);return bytes
    }
    static int readbackPayloads(HipoReader back,File indexFile,int expected){
        int readback=0
        indexFile.withReader('UTF-8'){index->
            String header=index.readLine();need(header!=null,'Missing native event audit header')
            List<String> columns=header.split('\t',-1).toList()
            int hashColumn=columns.indexOf('output_payload_sha256')
            need(hashColumn>=0,'Missing output-payload audit column')
            while(back.hasNext()){
                Event event=new Event();back.nextEvent(event)
                String line=index.readLine();need(line!=null,'Missing native event audit row')
                String[] fields=line.split('\t',-1)
                need(fields.length==columns.size() && fields[hashColumn]==sha(payload(event)),
                     'Reopened native event payload differs at record '+readback)
                readback++
                if(readback%10000==0||readback==expected)say('READBACK '+readback+' / '+expected)
            }
            need(index.readLine()==null,'Extra native event audit rows')
        }
        need(readback==expected,'Reopened native record coverage differs')
        return readback
    }
    static Event copyEvent(Event event){Event result=new Event();result.initFrom(payload(event));return result}
    static boolean derived(String name){!RAW.contains(name)&&(name.startsWith('AHDC::')||name.startsWith('ATOF::')||name.startsWith('ALERT::'))}
    static boolean changeable(String name){derived(name)||name=='COAT::config'}
    static byte[] protectedPayload(Event event,SchemaFactory schemas){
        Event copy=copyEvent(event)
        for(Schema s:schemas.getSchemaList())if(changeable(s.getName()))while(copy.remove(s)){}
        return payload(copy)
    }
    static Bank bank(Event event,SchemaFactory schemas,String name){
        if(!schemas.hasSchema(name))return null
        Bank value=new Bank(schemas.getSchema(name));event.read(value);return value
    }
    static int rows(Bank b){b==null?0:b.getRows()}
    static Map shape(Schema s){
        List fields=[];for(int i=0;i<s.getElements();i++){String n=s.getElementName(i);fields.add([n,s.getType(n)])}
        return [group:s.getGroup(),item:s.getItem(),fields:fields]
    }
    static Map dictionary(SchemaFactory sf){
        Map result=new TreeMap();for(Schema s:sf.getSchemaList())result[s.getName()]=new JsonSlurper().parseText(s.getJsonString());return result
    }
    static void addSchema(SchemaFactory sf,Schema s){
        need(!sf.hasSchema(s.getName())&&!sf.hasSchema(s.getGroup(),s.getItem()),'Schema name/group collision: '+s.getName())
        sf.addSchema(s.getCopy())
        need(sf.hasSchema(s.getName())&&shape(sf.getSchema(s.getName()))==shape(s),'Native schema insertion failed: '+s.getName())
    }
    static SchemaFactory mergedSchemas(SchemaFactory input,SchemaFactory runtime){
        for(String name:['RUN::config','AHDC::adc','AHDC::wf','ATOF::tdc','REC::Event','REC::Particle','MC::Particle','COAT::config']){
            if(input.hasSchema(name))need(runtime.hasSchema(name)&&shape(input.getSchema(name))==shape(runtime.getSchema(name)),
                'Input/runtime schema mismatch for native input '+name)
        }
        SchemaFactory merged=new SchemaFactory()
        for(Schema s:input.getSchemaList())if(!changeable(s.getName()))addSchema(merged,s)
        for(Schema s:runtime.getSchemaList())if(changeable(s.getName()))addSchema(merged,s)
        for(String name:['RUN::config','AHDC::adc','AHDC::hits','AHDC::kftrack','COAT::config'])
            need(merged.hasSchema(name),'Required output schema missing: '+name)
        return merged
    }
    static List<Map> selection(File file,int expected,int expectedRun,int sourceRecords){
        List<Map> items=[];long last=-1
        file.withReader('UTF-8'){r->
            List header=r.readLine()?.split('\t',-1) as List
            need(header!=null&&header.toSet().size()==header.size()&&header.containsAll(IDS),'Invalid fixed selection header')
            String line
            while((line=r.readLine())!=null){
                List fields=line.split('\t',-1) as List;need(fields.size()==header.size(),'Malformed selection row')
                Map item=[:]
                for(String n:IDS){String s=fields[header.indexOf(n)];need(s==~/[0-9]+/,'Invalid selection integer '+n);item[n]=Long.parseLong(s)}
                need(item.source_record>last&&item.source_record<sourceRecords&&item.run==expectedRun&&item.expected_adc_rows>0,'Invalid fixed event identity/order')
                last=item.source_record;items.add(item)
            }
        }
        need(items.size()==expected,'Fixed selection count differs from '+expected);return items
    }
    static void identity(Event event,SchemaFactory sf,Map item,boolean rejectOld){
        Bank run=bank(event,sf,'RUN::config')
        need(rows(run)==1,'Missing/repeated RUN::config for source record '+item.source_record)
        need(run.getInt('run',0)==item.run&&run.getInt('event',0)==item.event&&run.getLong('timestamp',0)==item.timestamp,
            'Run/event/timestamp mismatch for source record '+item.source_record)
        need(rows(bank(event,sf,'AHDC::adc'))==item.expected_adc_rows,'Raw ADC row count changed for source record '+item.source_record)
        need(rows(bank(event,sf,'AHDC::wf'))==0,'Unexpected waveform rows: baseline must use the verified ADC skim')
        if(rejectOld)for(Schema s:sf.getSchemaList())if(derived(s.getName()))
            need(!event.hasBank(s),'Unexpected old reconstructed bank in skim: '+s.getName())
    }
    static Map exportTable(IndexedTable table,int indices,File file){
        need(table!=null&&table.getRowCount()>0,'Empty/missing native calibration table '+file.name)
        need(table.getList().getIndexSize()==indices,'Wrong native table index count '+file.name)
        List<String> values=table.getEntryMap().entrySet().sort{a,b->a.value<=>b.value}.collect{it.key.toString()}
        List<String> columns=(0..<indices).collect{table.getColumnName(it)}+values
        long nonfinite=0
        file.withWriter('UTF-8'){w->
            w.println(columns.join('\t'))
            for(Long hash:table.getList().getMap().keySet().sort()){
                List row=(0..<indices).collect{table.getList().getIndexGenerator().getIndex(hash,it)}
                def entry=table.getList().getMap().get(hash)
                for(String n:values){Number value=entry.getValue(table.getEntryMap().get(n));if(!Double.isFinite(value.doubleValue()))nonfinite++;row.add(value)}
                w.println(row.collect{it.toString()}.join('\t'))
            }
        }
        need(nonfinite==0,'Native calibration contains nonfinite values; retained in '+file.name)
        return [rows:table.getRowCount(),indices:indices,columns:columns,sha256:sha(file.bytes),file:file.name]
    }
    static void checkedTimestamp(String literal,String zone){
        need(literal==~/[0-9]{2}\/[0-9]{2}\/[0-9]{4}-[0-9]{2}:[0-9]{2}:[0-9]{2}/,'Timestamp must use MM/dd/yyyy-HH:mm:ss')
        def formatter=DateTimeFormatter.ofPattern('MM/dd/uuuu-HH:mm:ss').withResolverStyle(ResolverStyle.STRICT)
        LocalDateTime wall=LocalDateTime.parse(literal,formatter)
        need(ZoneId.of(zone).rules.getValidOffsets(wall).size()==1,'Timestamp is ambiguous or nonexistent in '+zone)
    }
    static Map requestStudy(Map q){
        need(q.study_file!=null,'Missing immutable study configuration path')
        File path=new File(q.study_file.toString()).canonicalFile
        need(path.isFile(),'Immutable Study.json is missing')
        Map study=(Map)new JsonSlurper().parse(path)
        need(study.schema_version==2,'Unsupported study schema')
        String digest=sha(JsonOutput.toJson(new TreeMap(study)).getBytes(StandardCharsets.UTF_8))
        need(q.study_sha256==digest,'Study configuration hash differs from request')
        File t0input=new File(path.parentFile,'T0_Input.txt')
        File t0config=new File(path.parentFile,'T0_Config.json')
        need(t0input.isFile() && t0config.isFile(),'Frozen t0 input/configuration missing')
        need(q.t0_input_sha256==fileSha(t0input) && q.t0_config_sha256==fileSha(t0config),
             'Frozen t0 input/configuration differs from reconstruction request')
        for(String field:['run','source_records']){
            Object value=study[field]
            need((value instanceof Integer||value instanceof Long)&&((Number)value).longValue()>0&&((Number)value).longValue()<=Integer.MAX_VALUE,
                 'Study '+field+' must be a positive signed 32-bit integer')
        }
        need(q.run==study.run&&q.expected_events==study.source_records,'Request run/source count differs from immutable study')
        need(q.variation==study.ccdb_variation&&q.production_time_literal==study.production_time_literal&&
             q.other_timestamp==study.production_time_literal&&q.calibration_timezone==study.calibration_timezone,
             'Request calibration context differs from immutable study')
        need(study.ccdb_variation.toString()==~/[A-Za-z0-9_][A-Za-z0-9_.-]{0,95}/,'Invalid CCDB variation')
        checkedTimestamp(study.production_time_literal.toString(),study.calibration_timezone.toString())
        checkedTimestamp(q.ahdc_timestamp.toString(),study.calibration_timezone.toString())
        return study
    }
    static void timestampCheck(Map q,File out){
        requestStudy(q)
        String ahdcStamp=q.ahdc_timestamp.toString()
        need(TimeZone.getDefault().getID()==q.calibration_timezone,'JVM timezone differs from immutable study')
        String expected='sqlite:///'+new File(q.database.toString()).canonicalPath
        need(System.getenv('CCDB_CONNECTION')==expected,'CCDB_CONNECTION must name the private candidate SQLite')
        // Official CCDB has verified the private 576-wire table. Native engine
        // initialization/readback below checks the actual loaded constants.
        json(new File(out,'Native_CCDB_Context.json'),[run:q.run,variation:q.variation,timezone:TimeZone.getDefault().ID,
            study_sha256:q.study_sha256,connection:expected,AHDC_timestamp:ahdcStamp,other_engine_timestamp:q.other_timestamp,
            calibration_written:false,direct_sqlite_table_edit:false,
            note:'AHDC uses the newly added private calibration assignment; MAGFIELDS/ATOF/ALERT retain the configured production timestamp.'])
    }
    static LinkedHashMap<String,ReconstructionEngine> engines(File out,Map q){
        LinkedHashMap<String,ReconstructionEngine> engines=[MAGFIELDS:new RecookMagFields(),ATOF:new RecookATOF(),AHDC:new RecookAHDC(),ALERT:new RecookALERT()]
        Map configs=[:],tables=[:];File tableDir=new File(out,'Native_Tables');tableDir.mkdirs()
        engines.each{label,engine->
            String stamp=(label=='AHDC'?q.ahdc_timestamp.toString():q.other_timestamp.toString())
            Map<String,String> config=[variation:q.variation.toString(),timestamp:stamp]
            if(label=='MAGFIELDS')config.putAll([magfieldSolenoidMap:'Symm_solenoid_r601_phi1_z1201_13June2018.dat',magfieldTorusMap:'Full_torus_r251_phi181_z251_25Jan2021.dat'])
            // Match production placement exactly. ALERT's native default is AI_GNN.
            if(label=='AHDC')config.Mode='AI_GNN'
            EngineData data=new EngineData();data.setData(EngineDataType.JSON.mimeType(),JsonOutput.toJson(config));engine.configure(data)
            need(engine.initSucceeded&&!engine.getFatal(),'Native '+label+' initialization failed: '+engine.initFailure)
            need(engine.getConfigMap()==config,'Native engine config differs: '+label)
            def manager=engine.getConstantsManager()
            need(manager!=null&&manager.getVariation()==q.variation,'Native constants context differs: '+label)
            configs[label]=[native_class:engine.getClass().getSuperclass().name,configuration:config,init_pass:true]
            for(def entry:TABLES[label].entrySet()){
                IndexedTable table=manager.getConstants(((Number)q.run).intValue(),entry.key)
                need(manager.getRequestStatus()==0,'Native calibration lookup failed: '+label+' '+entry.key)
                String filename=label+'_'+entry.key.substring(1).replace('/','_')+'.tsv'
                Map saved=exportTable(table,entry.value,new File(tableDir,filename))
                if(entry.key in ['/calibration/alert/ahdc/time_to_distance_wire','/calibration/alert/ahdc/gains'])
                    need(saved.rows==576,'Expected 576 native calibration rows: '+entry.key)
                tables[label+':'+entry.key]=saved
            }
        }
        // Read the same native geometry-provider context used by AHDCEngine and ALERTEngine.
        // Their two-argument constructor uses run/default/current lookup in the private frozen database.
        // This records that behavior; it does not override native geometry or its lookup time.
        DatabaseConstantProvider geometryProvider=new DatabaseConstantProvider(((Number)q.run).intValue(),'default')
        try {
            for(def item:['/geometry/alert/ahdc/layer_alignment':2,'/geometry/alert/ahdc/wire_alignment':3].entrySet()) {
                String path=item.key; int indices=((Number)item.value).intValue()
                String filename='GEOMETRY_'+path.substring(1).replace('/','_')+'.tsv'
                tables['GEOMETRY:'+path]=exportTable(geometryProvider.readTable(path,indices),indices,new File(tableDir,filename))
            }
        } finally { geometryProvider.disconnect() }
        if(q.reference_native_tables!=null) {
            File reference=new File(q.reference_native_tables.toString())
            need(reference.isDirectory(),'Common-baseline native table directory missing')
            for(def entry:tables.entrySet()) {
                if(entry.key=='AHDC:/calibration/alert/ahdc/time_to_distance_wire')continue
                Map descriptor=(Map)entry.value
                verifyExpectedTable(new File(reference,descriptor.file.toString()),
                                    new File(tableDir,descriptor.file.toString()),((Number)descriptor.indices).intValue())
            }
        }
        need(tables['AHDC:/calibration/alert/ahdc/gains'].sha256==tables['ALERT:/calibration/alert/ahdc/gains'].sha256,'AHDC and ALERT loaded different native gains')
        json(new File(out,'Native_Engines.json'),[service_order:engines.keySet() as List,engines:configs,tables:tables,
            configured_AHDC_Mode:'AI_GNN',production_Mode_key_location:'AHDC',ALERT_Mode_key:'absent; production native default left unchanged',
            ATOF_UseStartTime:'native default true; retained production REC::Event',engine_init_exceptions_checked:true,
            output_bank_policy:'Reject stale reconstructed banks in the input; append native outputs; preserve every other input payload except COAT::config provenance.',
            geometry_readback_context:[run:q.run,variation:'default',date:'current native provider lookup in frozen private SQLite',native_geometry_override:false],
            non_t2d_tables_compared_with_common_baseline:q.reference_native_tables!=null,
            new_calibration_fits:0,nonfinite_replacements:0])
        return engines
    }
    // Custom file/readback validation only; no native calibration or reconstruction calculation is changed.
    static void verifyExpectedTable(File expected,File actual,int indices){
        need(expected.isFile()&&actual.isFile(),'Missing declared/native calibration table: '+actual.name)
        List<String> e=expected.readLines('UTF-8').findAll{!it.trim().isEmpty()}
        List<String> a=actual.readLines('UTF-8').findAll{!it.trim().isEmpty()}
        need(e.size()>1 && a.size()>1,'Empty calibration table: '+actual.name)
        List<String> ec=e[0].split('\t',-1).toList(),ac=a[0].split('\t',-1).toList()
        need(ec==ac && ec.size()>indices,'Calibration column contract differs: '+actual.name)
        Map<String,List<String>> em=[:],am=[:]
        [e,a].eachWithIndex{List<String> lines,int which->
            Map<String,List<String>> dest=which==0?em:am
            for(int n=1;n<lines.size();n++){
                List<String> row=lines[n].split('\t',-1).toList()
                need(row.size()==ec.size(),'Malformed calibration row: '+actual.name)
                String key=row.take(indices).collect{new BigDecimal(it).intValueExact().toString()}.join(':')
                need(!dest.containsKey(key),'Duplicate calibration key: '+key);dest[key]=row
            }
        }
        need(em.keySet()==am.keySet(),'Native calibration keys differ: '+actual.name)
        for(String key:em.keySet())for(int c=0;c<ec.size();c++){
            double ev=Double.parseDouble(em[key][c]),av=Double.parseDouble(am[key][c])
            need(Double.isFinite(ev)&&Double.isFinite(av),'Nonfinite calibration readback: '+actual.name)
            need(Math.abs(ev-av)<=1e-11*(1.0+Math.max(Math.abs(ev),Math.abs(av))),
                 'Native calibration mismatch '+actual.name+' '+key+' '+ec[c])
        }
    }

    static void verifyExpectedT2D(File expected,File actual){
        need(expected.isFile()&&actual.isFile(),'Missing expected/native T2D table')
        List<String> e=expected.readLines('UTF-8'),a=actual.readLines('UTF-8')
        need(e.size()==577&&a.size()==577,'T2D reference/native table must have 576 rows')
        need(e[0]==a[0]&&e[0].split('\t',-1).size()==19,'T2D column contract differs')
        Map<String,List<String>> em=[:],am=[:]
        [e, a].eachWithIndex { List<String> lines,int group ->
            Map<String,List<String>> m=group==0?em:am
            for(int k=1;k<lines.size();k++){
                List<String> row=(lines[k].split('\t',-1) as List<String>)
                need(row.size()==19,'Malformed T2D row at '+k)
                String key=row.take(3).join(':');need(!m.containsKey(key),'Duplicate T2D key '+key);m[key]=row
            }
        }
        need(em.keySet()==am.keySet()&&em.size()==576,'Native T2D wire identities differ')
        for(String key:em.keySet())for(int k=0;k<19;k++){
            double ev=Double.parseDouble(em[key][k]),av=Double.parseDouble(am[key][k])
            need(Double.isFinite(ev)&&Double.isFinite(av),'Nonfinite CCDB readback '+key)
            need(Math.abs(ev-av)<=1.0e-10*(1.0+Math.max(Math.abs(ev),Math.abs(av))),
                 'Native engine T2D is not the requested private calibration: '+key+' column '+e[0].split('\t',-1)[k])
        }
        say('NATIVE AHDC T2D READBACK PASS: 576 wires equal official private CCDB plan')
    }
    static Map metadata(Event event,SchemaFactory sf,int expectedRun){
        Bank run=bank(event,sf,'RUN::config')
        if(rows(run)==0)return [status:'RUN_CONFIG_MISSING',run:null,event:null,timestamp:null,rows:0]
        if(rows(run)!=1)return [status:'RUN_CONFIG_REPEATED',run:null,event:null,timestamp:null,rows:rows(run)]
        int r=run.getInt('run',0); long ev=run.getInt('event',0); long ts=run.getLong('timestamp',0)
        if(r==0)return [status:'RUN_ZERO',run:r,event:ev,timestamp:ts,rows:1]
        need(r==expectedRun,'Unexpected nonzero run '+r+'; study expects '+expectedRun)
        return [status:'OK',run:r,event:ev,timestamp:ts,rows:1]
    }
    static void rejectStale(Event event,SchemaFactory sf,int n){
        need(rows(bank(event,sf,'AHDC::wf'))==0,'Unexpected waveform rows in wire-filtered sample at record '+n)
        for(Schema s:sf.getSchemaList())if(derived(s.getName()))
            need(!event.hasBank(s),'Unexpected old reconstructed bank in wire skim at record '+n+': '+s.getName())
    }
    static Map run(File request){
        Map q=(Map)new JsonSlurper().parse(request)
        File source=new File(q.input.toString()).canonicalFile,out=new File(q.output_dir.toString()).canonicalFile,target=new File(q.output_hipo.toString()).canonicalFile
        int expected=((Number)q.expected_events).intValue()
        need(expected>0,'Expected event count must be positive')
        need(source.isFile()&&out.isDirectory()&&target.parentFile==out&&source!=target&&!target.exists(),'Missing input/results or existing/unsafe output')
        need(new File(System.getenv('CLAS12DIR')).canonicalFile==new File(q.runtime.toString()).canonicalFile,'Native runtime differs from the pinned production runtime')
        HipoReader reader=new HipoReader();HipoWriter writer=null;boolean open=false
        int processed=0,readback=0,metadataRecords=0;long hitRows=0,trackRows=0;Map failures=[:],empty=[:],metadataCounts=[:]
        try{
            reader.open(source.path);open=true;need(reader.getEventCount()==expected,'Input event count differs from request')
            SchemaFactory input=reader.getSchemaFactory(),runtime=new SchemaFactory()
            runtime.initFromDirectory(new File(q.runtime.toString(),'etc/bankdefs/hipo4').path)
            SchemaFactory schemas=mergedSchemas(input,runtime)
            json(new File(out,'Schema_Audit.json'),[source:dictionary(input),output:dictionary(schemas),
                untouched_schemas_preserved:true,derived_schemas_from_pinned_runtime:true])
            say('PREFLIGHT: '+expected+' wire-filtered records; stale ALERT reconstruction banks are rejected event-by-event.')
            timestampCheck(q,out)
            LinkedHashMap<String,ReconstructionEngine> nativeEngines=engines(out,q)
            need(q.expected_t0_table!=null && q.expected_t0_sha256!=null,'Expected private t0 table not declared')
            File expectedT0=new File(q.expected_t0_table.toString())
            need(expectedT0.isFile() && fileSha(expectedT0)==q.expected_t0_sha256,'Expected t0 file changed')
            File nativeT0=new File(out,'Native_Tables/AHDC_calibration_alert_ahdc_time_offsets.tsv')
            verifyExpectedTable(expectedT0,nativeT0,3)
            need(nativeT0.readLines('UTF-8').size()==577,'Expected all 576 native t0 rows')
            json(new File(out,'Native_T0_Verification.json'),[status:'EXPECTED_T0_READBACK_PASS',rows:576,
                expected_file:expectedT0.canonicalPath,expected_sha256:q.expected_t0_sha256,
                native_file:nativeT0.canonicalPath,native_sha256:fileSha(nativeT0),
                input_sha256:q.t0_input_sha256,configuration_sha256:q.t0_config_sha256,
                numerical_keyed_comparison:true,performed_before_event_loop:true])
            need(q.expected_t2d_table!=null,'Expected private CCDB T2D table not declared')
            verifyExpectedT2D(new File(q.expected_t2d_table.toString()),
                new File(out,'Native_Tables/AHDC_calibration_alert_ahdc_time_to_distance_wire.tsv'))
            writer=new HipoWriter(schemas);writer.setCompressionType(2);writer.open(target.path)
            new File(out,'Event_Index.tsv').withWriter('UTF-8'){index->
                index.println('recook_record\tmetadata_status\trun\tevent\ttimestamp\tadc_rows\thit_rows\tkftrack_rows\tMAGFIELDS_return\tATOF_return\tAHDC_return\tALERT_return\tinput_protected_sha256\toutput_protected_sha256\toutput_payload_sha256')
                for(int n=0;n<expected;n++){
                    Event event=new Event();reader.getEvent(event,n);rejectStale(event,input,n)
                    Map meta=metadata(event,input,((Number)q.run).intValue());metadataCounts[meta.status]=((Number)(metadataCounts[meta.status]?:0)).intValue()+1
                    String protectedBefore=sha(protectedPayload(event,schemas))
                    List returns=['SKIPPED_METADATA','SKIPPED_METADATA','SKIPPED_METADATA','SKIPPED_METADATA']
                    Event cooked
                    if(meta.status=='OK'){
                        HipoDataEvent data=new HipoDataEvent(event,schemas);returns=[]
                        nativeEngines.each{label,engine->
                            engine.lastAccepted=null;engine.processDataEvent(data)
                            need(!engine.getFatal()&&engine.getConstantsManager().getRequestStatus()==0,'Native '+label+' reported a fatal/calibration error at '+n)
                            need(engine.lastAccepted!=null,'Native '+label+' callback was skipped at '+n)
                            returns.add(engine.lastAccepted)
                            if(!engine.lastAccepted)failures[label]=((Number)(failures[label]?:0)).intValue()+1
                        }
                        cooked=data.getHipoEvent()
                    }else{
                        metadataRecords++;cooked=copyEvent(event)
                    }
                    need(cooked.getEventTag()==event.getEventTag()&&cooked.getEventMask()==event.getEventMask(),'Event tag/mask changed at '+n)
                    String protectedAfter=sha(protectedPayload(cooked,schemas))
                    need(protectedAfter==protectedBefore,'Raw or non-ALERT payload changed at '+n)
                    int hits=rows(bank(cooked,schemas,'AHDC::hits')),tracks=rows(bank(cooked,schemas,'AHDC::kftrack'))
                    if(meta.status=='OK'&&hits==0)empty.no_AHDC_hits=((Number)(empty.no_AHDC_hits?:0)).intValue()+1
                    if(meta.status=='OK'&&tracks==0)empty.no_AHDC_kftrack=((Number)(empty.no_AHDC_kftrack?:0)).intValue()+1
                    hitRows+=hits;trackRows+=tracks
                    byte[] bytes=payload(cooked);String hash=sha(bytes);writer.addEvent(bytes)
                    index.println(([n,meta.status,meta.run?:'',meta.event?:'',meta.timestamp?:'',rows(bank(event,input,'AHDC::adc')),hits,tracks]+returns+[protectedBefore,protectedAfter,hash]).join('\t'))
                    processed++
                    if(processed%1000==0||processed==expected){index.flush();say('RECOOK '+processed+' / '+expected+'; AHDC hits '+hitRows+'; KF tracks '+trackRows)}
                }
            }
            writer.close();writer=null;reader.close();open=false
            need(processed==expected&&hitRows>0,'Incomplete reconstruction or no AHDC hits in any physics event')
            HipoReader back=new HipoReader()
            try{
                back.open(target.path);need(back.getEventCount()==expected,'Output HIPO has the wrong event count')
                need(dictionary(back.getSchemaFactory())==dictionary(schemas),'Output dictionary differs from the checked dictionary')
                readback=readbackPayloads(back,new File(out,'Event_Index.tsv'),expected)
            }finally{back.close()}
            need(readback==expected,'Readback did not cover all events')
            Map report=[status:'RECOOK_NATIVE_READBACK_PASS',study_sha256:q.study_sha256,run:q.run,variation:q.variation,
                t0_input_sha256:q.t0_input_sha256,t0_config_sha256:q.t0_config_sha256,expected_t0_verified:true,
                production_time_literal:q.production_time_literal,calibration_timezone:q.calibration_timezone,input_events:expected,output_events:processed,readback_events:readback,
                input:source.path,staging_output:target.path,output_bytes:target.length(),output_sha256:fileSha(target),
                reopened_payloads_match_event_index:true,AHDC_hit_rows:hitRows,AHDC_kftrack_rows:trackRows,
                metadata_records_preserved_without_detector_reconstruction:metadataRecords,metadata_status_counts:metadataCounts,
                native_false_returns:failures,events_without_output_banks:empty,
                native_false_returns_note:'Native callback false is retained as detector outcome; no physics event is dropped. Exceptions and fatal/database errors abort publication.',
                untouched_payloads_preserved:true,raw_banks_preserved:true,event_tags_and_masks_preserved:true,
                derived_schemas_from_pinned_runtime:true,additional_wire_cut:false,nonfinite_replacements:0,
                new_calibration_fits:0,calibration_written:false,reconstruction_run:true,
                production_gain_or_T2D_identity_claimed:false,complete:true,completed:java.time.Instant.now().toString()]
            json(new File(out,'Recook.json'),report)
            say('NATIVE RECOOK READBACK PASS: '+expected+' records written and reopened; full-cut recount is next.')
            return report
        }catch(Throwable error){
            json(new File(out,'Native_Failure.json'),[status:'FAILED_EVIDENCE_RETAINED',error:error.toString(),processed_events:processed,
                readback_events:readback,AHDC_hit_rows:hitRows,AHDC_kftrack_rows:trackRows,native_false_returns:failures,
                complete:false,nonfinite_replacements:0])
            throw error
        }finally{if(writer!=null)writer.close();if(open)reader.close()}
    }
    static Map selfTest(File out){
        need(!out.exists()||out.list().length==0,'Self-test directory must be empty');out.mkdirs()
        SchemaFactory sf=new SchemaFactory();sf.initFromDirectory(System.getenv('CLAS12DIR')+'/etc/bankdefs/hipo4')
        def builder=new Schema.SchemaBuilder('TEST::untouched',33000,1)
        builder.addEntry('value','D','nonfinite preservation').addEntry('stamp','L','integer preservation')
        addSchema(sf,builder.build())
        Event input=new Event();input.setEventTag(7);input.setEventMask(83)
        Bank run=new Bank(sf.getSchema('RUN::config'),1);run.putInt('run',0,22522);run.putInt('event',0,138);run.putLong('timestamp',0,5727217811L);input.write(run)
        Bank adc=new Bank(sf.getSchema('AHDC::adc'),4)
        for(int r=0;r<4;r++){adc.putInt('ADC',r,700+r);adc.putFloat('time',r,[Float.intBitsToFloat(0x7fc01234),Float.POSITIVE_INFINITY,Float.NEGATIVE_INFINITY,-0.0f][r])};input.write(adc)
        Bank unknown=new Bank(sf.getSchema('TEST::untouched'),1);unknown.putDouble('value',0,Double.longBitsToDouble(0x7ff8000000001234L));unknown.putLong('stamp',0,Long.MAX_VALUE);input.write(unknown)
        byte[] before=protectedPayload(input,sf);Event cooked=copyEvent(input)
        Bank hits=new Bank(sf.getSchema('AHDC::hits'),1);hits.putInt('adc',0,777);cooked.write(hits)
        HipoDataEvent wrapped=new HipoDataEvent(cooked,sf);def coat=wrapped.createBank('COAT::config',3)
        coat.setByte('json',0,(byte)123);coat.setByte('json',1,(byte)125);coat.setByte('json',2,(byte)0);wrapped.appendBank(coat)
        need(Arrays.equals(before,protectedPayload(cooked,sf)),'Protected payload check failed after adding native-shaped outputs')
        File target=new File(out,'Synthetic_Baseline.hipo');HipoWriter w=new HipoWriter(sf);w.setCompressionType(2);w.open(target.path);w.addEvent(payload(cooked));w.close()
        HipoReader r=new HipoReader();r.open(target.path);Event saved=new Event();r.nextEvent(saved)
        need(r.getEventCount()==1&&Arrays.equals(payload(saved),payload(cooked)),'Native full event readback differs')
        need(Arrays.equals(before,protectedPayload(saved,sf))&&saved.getEventTag()==7&&saved.getEventMask()==83,'Native raw/unknown data preservation failed');r.close()
        need(fileSha(target)==sha(target.bytes),'Streaming native file digest differs')
        File indexFile=new File(out,'Synthetic_Event_Index.tsv')
        indexFile.setText('output_payload_sha256\n'+sha(payload(cooked))+'\n','UTF-8')
        HipoReader verified=new HipoReader()
        try{verified.open(target.path);need(readbackPayloads(verified,indexFile,1)==1,'Indexed payload readback failed')}finally{verified.close()}
        indexFile.setText('output_payload_sha256\n'+'0'*64+'\n','UTF-8')
        boolean badIndexRejected=false;HipoReader invalid=new HipoReader()
        try{invalid.open(target.path);readbackPayloads(invalid,indexFile,1)}catch(IllegalStateException expected){badIndexRejected=true}finally{invalid.close()}
        need(badIndexRejected,'Corrupted event-index hash was not rejected')
        SchemaFactory merged=mergedSchemas(sf,sf);need(shape(merged.getSchema('TEST::untouched'))==shape(sf.getSchema('TEST::untouched')),'Unknown schema was lost')
        Event corrupt=copyEvent(cooked);Bank changed=bank(corrupt,sf,'AHDC::adc');changed.putInt('ADC',0,999);corrupt.remove(changed.getSchema());corrupt.write(changed)
        need(!Arrays.equals(before,protectedPayload(corrupt,sf)),'Raw mutation was not detected')
        boolean rejected=false;try{identity(input,sf,[source_record:156,run:22522,event:139,timestamp:5727217811L,expected_adc_rows:4],false)}catch(IllegalStateException expected){rejected=true}
        need(rejected,'Wrong event identity was not rejected')
        need(metadata(input,sf,22522).status=='OK','Reference fixture run was rejected')
        boolean wrongRunRejected=false
        try{metadata(input,sf,12345)}catch(IllegalStateException expected){wrongRunRejected=true}
        need(wrongRunRejected,'Metadata accepted a run different from the configured run')
        Event alternate=copyEvent(input);Bank alternateRun=bank(alternate,sf,'RUN::config')
        alternateRun.putInt('run',0,12345);alternate.remove(alternateRun.getSchema());alternate.write(alternateRun)
        need(metadata(alternate,sf,12345).status=='OK','Alternate configured run was rejected')
        Map report=[status:'NATIVE_SELF_TEST_PASS',synthetic_only:true,real_detector_reconstruction_run:false,
            full_payload_native_readback:true,indexed_payload_readback_verified:true,corrupted_index_hash_rejected:true,
            streaming_file_digest_verified:true,unknown_bank_preserved:true,NaN_Inf_signed_zero_bitwise_preserved:true,
            tag_mask_preserved:true,raw_mutation_detected:true,wrong_identity_rejected:true,
            configured_run_metadata_checked:true,wrong_nonzero_run_rejected:true,
            mixed_source_runtime_dictionary_checked:true,nonfinite_replacements:0,java:System.getProperty('java.version'),groovy:GroovySystem.version]
        json(new File(out,'Native_SelfTest.json'),report);say('NATIVE SELF TEST PASS');return report
    }
}
if(args.length==2&&args[0]=='--self-test')NativeRecook.selfTest(new File(args[1]))
else if(args.length==1)NativeRecook.run(new File(args[0]))
else throw new IllegalArgumentException('Usage: Reconstruct.groovy Request.json | --self-test OUTPUT_DIR')
