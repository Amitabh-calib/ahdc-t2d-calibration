/* Independent driver-only fixtures. No detector inference or recook is claimed.
 * All input events have run==0. The engine-initialization seam is replaced by an
 * empty service map solely to exercise the metadata and I/O contracts without
 * opening a CCDB connection or loading a neural model.
 */
import groovy.json.JsonOutput
import groovy.json.JsonSlurper
import org.jlab.jnp.hipo4.data.Bank
import org.jlab.jnp.hipo4.data.Event
import org.jlab.jnp.hipo4.data.Schema
import org.jlab.jnp.hipo4.data.SchemaFactory
import org.jlab.jnp.hipo4.io.HipoReader
import org.jlab.jnp.hipo4.io.HipoWriter
import java.security.MessageDigest
import org.jlab.clas.reco.ReconstructionEngine
import org.jlab.io.base.DataEvent

class ContractThrowEngine extends ReconstructionEngine {
    Boolean returned
    ContractThrowEngine(){super('TEST6DriverFixture','Test6 review','1')}
    boolean init(){true}
    void detectorChanged(int run){}
    boolean processDataEventUser(DataEvent event){throw new IllegalStateException('INTENTIONAL_CALLBACK_EXCEPTION')}
}

assert args.length==3
File driver=new File(args[0]).canonicalFile
File runtime=new File(args[1]).canonicalFile
File out=new File(args[2]).canonicalFile
assert !out.exists();out.mkdirs()
GroovyClassLoader loader=new GroovyClassLoader(this.class.classLoader)
loader.parseClass(driver)
Class helper=loader.loadClass('Test6Native')
int bypassedInitializations=0
helper.metaClass.static.engines={Map request, File output ->
    bypassedInitializations++
    new LinkedHashMap()
}
SchemaFactory nativeSchemas=new SchemaFactory()
nativeSchemas.initFromDirectory(new File(runtime,'etc/bankdefs/hipo4').path)
List reports=[]

def fixture={String label,String changedSchema,boolean present->
    File here=new File(out,label);here.mkdirs()
    SchemaFactory input=new SchemaFactory()
    for(String name:['RUN::config','AHDC::adc'])input.addSchema(nativeSchemas.getSchema(name).getCopy())
    Schema stored=nativeSchemas.getSchema(changedSchema).getCopy()
    if(label!='compatible_metadata')stored=new Schema.SchemaBuilder(changedSchema,stored.getGroup(),stored.getItem())
        .addEntry('oldValue','I','deliberately incompatible old layout').build()
    input.addSchema(stored)
    Schema opaque=new Schema.SchemaBuilder('TEST6::opaque',32701,4).addEntry('value','D','opaque control').build()
    input.addSchema(opaque)
    Event event=new Event();event.setEventTag(23);event.setEventMask(17)
    Bank rc=new Bank(input.getSchema('RUN::config'),1)
    rc.putInt('run',0,0);rc.putInt('event',0,0);rc.putLong('timestamp',0,100L);event.write(rc)
    Bank preserved=new Bank(opaque,3)
    preserved.putDouble('value',0,Double.longBitsToDouble(0x7ff8000000000042L))
    preserved.putDouble('value',1,Double.POSITIVE_INFINITY);preserved.putDouble('value',2,-0.0d)
    event.write(preserved)
    if(present){
        Bank derived=new Bank(stored,1)
        if(label!='compatible_metadata')derived.putInt('oldValue',0,0x01020304)
        event.write(derived)
    }
    File inputFile=new File(here,'Input.hipo')
    HipoWriter writer=new HipoWriter(input);writer.setCompressionType(2);writer.open(inputFile.path)
    writer.addEvent(helper.bytes(event) as byte[]);writer.close()
    Map q=[input:inputFile.path,events:1,run:22522,output_dir:here.path,runtime:runtime.path,
           output_hipo:new File(here,'Output.hipo').path,mode:'metadata_fixture']
    helper.inputAudit(q)
    q.source_identity=new File(here,'Source_Identity.json').path
    boolean shouldReject=present&&label!='compatible_metadata'
    Throwable problem=null;Map result=null
    try{result=helper.cook(q)}catch(Throwable t){problem=t}
    if(shouldReject){
        assert problem!=null
        assert problem.toString().contains('Metadata bank cannot be preserved under a different schema')
        assert !new File(q.output_hipo).exists()
        Map failure=new JsonSlurper().parse(new File(here,'Failure.json'))
        assert failure.phase=='reconstruction'&&failure.source_ordinal0==0&&failure.source_position1==1
        assert failure.completed_events==0&&!failure.complete
        reports.add([case:label,pass:true,incompatible_schema:changedSchema,rejected_before_event_write:true,
                     final_output_absent:true,source_ordinal0:failure.source_ordinal0,error:problem.toString()])
    }else{
        assert problem==null&&result.status=='VERIFIED_RECOOK'&&result.metadata_events==1
        HipoReader reader=new HipoReader()
        try{
            reader.open(q.output_hipo);assert reader.getEventCount()==1
            Event reopened=new Event();reader.nextEvent(reopened)
            assert Arrays.equals(helper.bytes(event) as byte[],helper.bytes(reopened) as byte[])
            assert helper.shape(reader.getSchemaFactory().getSchema(changedSchema))==helper.shape(nativeSchemas.getSchema(changedSchema))
        }finally{reader.close()}
        reports.add([case:label,pass:true,metadata_payload_byte_preserved:true,tag_mask_NaN_Inf_signed_zero_preserved:true,
                     output_schema_is_native:true,unused_incompatible_input_schema_allowed:!present])
    }
}
fixture('incompatible_metadata_hits','AHDC::hits',true)
fixture('incompatible_metadata_config','COAT::config',true)
fixture('compatible_metadata','AHDC::hits',true)
fixture('unused_old_schema','AHDC::hits',false)
assert bypassedInitializations==4

def failureFixture={String label,boolean callbackFailure->
    File here=new File(out,label);here.mkdirs()
    File inputFile=new File(here,'Input.hipo')
    HipoWriter writer=new HipoWriter(nativeSchemas);writer.setCompressionType(2);writer.open(inputFile.path)
    int count=callbackFailure?2:3
    for(int i=0;i<count;i++){
        Event e=new Event();Bank rc=new Bank(nativeSchemas.getSchema('RUN::config'),1)
        rc.putInt('run',0,callbackFailure&&i==1?22522:0);rc.putInt('event',0,i+1)
        rc.putLong('timestamp',0,100L+i);e.write(rc);writer.addEvent(helper.bytes(e) as byte[])
    }
    writer.close()
    Map q=[input:inputFile.path,events:count,run:22522,output_dir:here.path,runtime:runtime.path,
           output_hipo:new File(here,'Output.hipo').path,mode:'failure_fixture']
    helper.inputAudit(q);q.source_identity=new File(here,'Source_Identity.json').path
    int hashCalls=0
    if(callbackFailure){
        helper.metaClass.static.engines={Map request,File output ->
            bypassedInitializations++
            [ALERT:new ContractThrowEngine()] as LinkedHashMap
        }
    }else{
        helper.metaClass.static.hash={byte[] payload ->
            hashCalls++
            // Three hashes per output index row precede the first readback hash.
            hashCalls==10?'0'*64:MessageDigest.getInstance('SHA-256').digest(payload).encodeHex().toString()
        }
    }
    Throwable problem=null
    try{helper.cook(q)}catch(Throwable t){problem=t}
    assert problem!=null&&!new File(q.output_hipo).exists()
    Map failure=new JsonSlurper().parse(new File(here,'Failure.json'))
    if(callbackFailure){
        assert problem.toString().contains('INTENTIONAL_CALLBACK_EXCEPTION')
        assert failure.phase=='reconstruction'&&failure.source_ordinal0==1&&failure.source_position1==2
        assert failure.engine=='ALERT'&&failure.completed_events==1
    }else{
        assert hashCalls==10&&problem.toString().contains('Reopened output event differs at 0')
        assert failure.phase=='readback'&&failure.source_ordinal0==0&&failure.source_position1==1
        assert failure.engine==''&&failure.completed_events==3
        helper.metaClass.static.hash={byte[] payload ->MessageDigest.getInstance('SHA-256').digest(payload).encodeHex().toString()}
    }
    assert !failure.complete
    reports.add([case:label,pass:true,phase:failure.phase,source_ordinal0:failure.source_ordinal0,
                 source_position1:failure.source_position1,engine:failure.engine,completed_events:failure.completed_events,
                 final_output_absent:true,error:problem.toString()])
}
failureFixture('readback_first_event_failure',false)
failureFixture('native_wrapper_callback_exception',true)
assert bypassedInitializations==6
Map result=[all_passed:reports.every{it.pass},cases:reports,
    driver_sha256:MessageDigest.getInstance('SHA-256').digest(driver.bytes).encodeHex().toString(),
    scope:'Driver contract fixtures. Engine initialization intentionally bypassed. Synthetic run-0 metadata tests, an injected readback hash mismatch, and one throwing callback through the native ReconstructionEngine wrapper. No detector reconstruction or CCDB activity.',
    engine_initialization_bypasses:bypassedInitializations]
new File(out,'Driver_Contract_Results.json').text=JsonOutput.prettyPrint(JsonOutput.toJson(result))+'\n'
println(JsonOutput.toJson(result))
