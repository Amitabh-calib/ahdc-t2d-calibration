import groovy.json.JsonSlurper
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import java.util.concurrent.TimeUnit
import java.util.zip.ZipOutputStream
import java.util.zip.ZipEntry

File pack=new File(System.getProperty('test6.audit.home')).canonicalFile
Class support=new GroovyClassLoader(getClass().classLoader).parseClass(new File(pack,'AuditSupport.groovy'))
boolean nativeOnly=args.length==2 && args[0]=='--native-only'
support.demand(nativeOnly || args.length==3,
    'Usage: sh run.sh INPUT.hipo N OUTPUT_DIRECTORY | sh run.sh --native-only OUTPUT_DIRECTORY')
File input=nativeOnly ? null : new File(args[0]).canonicalFile
String requested=nativeOnly ? null : args[1]
if (!nativeOnly) {
    support.demand(input.isFile() && input.canRead(),'Input not found or not readable: '+input)
    support.demand(requested=='ALL' || (requested==~'[0-9]+') && Long.parseLong(requested)>0L,
        'The scope must be a positive event count or ALL; Test6 uses 400000')
}
File output=new File(nativeOnly?args[1]:args[2]).canonicalFile
File archive=new File(output.parentFile,output.name+'.zip')
File archivePartial=new File(archive.path+'.partial')
support.demand(!output.exists() && !archive.exists() && !archivePartial.exists(),'Choose a new output name; existing results will not be replaced: '+output)
support.demand(output.mkdirs(),'Cannot create fresh output directory '+output)
File logs=new File(output,'logs');support.demand(logs.mkdir(),'Cannot create logs directory')
String javaExecutable=new File(System.getProperty('java.home'),'bin/java').canonicalPath
String classpath=System.getProperty('java.class.path')
long started=System.nanoTime()
boolean finished=false
List results=[]
Map inputResult=null
List issues=[]

// Each native module has its own JVM. A quiet-mode stream failure cannot hide the parent report.
def execute={String title,String script,List<String> parameters,File log,int seconds ->
    println 'START '+title+' | '+log.path
    List<String> command=[javaExecutable,'-Xmx3g','-Djava.awt.headless=true','-Dtest6.audit.home='+pack.path,
        '-cp',classpath,'groovy.ui.GroovyMain',new File(pack,script).path]+parameters
    Process process=new ProcessBuilder(command).redirectErrorStream(true).start()
    Throwable[] streamError=[null] as Throwable[]
    Thread pump=Thread.start('log-'+title) {
        try {
            log.withWriter('UTF-8'){ writer ->
                process.inputStream.withReader('UTF-8'){ reader ->
                    String line
                    while ((line=reader.readLine())!=null) {
                        writer.write(line);writer.newLine();writer.flush()
                        println line;System.out.flush()
                    }
                }
            }
        } catch (Throwable error) {streamError[0]=error}
    }
    long stageStart=System.nanoTime(),lastNotice=stageStart
    boolean timeout=false
    while (!process.waitFor(5,TimeUnit.SECONDS)) {
        long now=System.nanoTime()
        if (seconds>0 && (now-stageStart)/1e9>seconds) {
            timeout=true;process.destroyForcibly();process.waitFor(10,TimeUnit.SECONDS);break
        }
        if ((now-lastNotice)/1e9>=30) {
            println 'RUNNING '+title+' | '+Math.round((now-stageStart)/1e9)+' s'
            System.out.flush();lastNotice=now
        }
    }
    pump.join(10000L)
    support.demand(!pump.alive,'Output stream did not close for '+title)
    support.demand(streamError[0]==null,'Log capture failed for '+title+': '+streamError[0])
    int code=timeout?124:process.exitValue()
    println 'END '+title+' | exit='+code
    return code
}

try {
    println 'TEST6 FRESH ERROR AUDIT | original official COATJAVA 14.2.0 classes'
    println 'Scope: '+(nativeOnly?'native fixture checks only':requested+' events from '+input.path)
    println 'This run cannot certify discovery of every possible unknown software bug.'
    Map identity=support.verify(pack,getClass().classLoader)
    support.save(new File(output,'Runtime.json'),identity)
    println 'OFFICIAL RUNTIME VERIFIED: '+identity.jars.size()+' JARs, '+identity.classes.size()+' loaded class identities'
    Map catalog=(Map)new JsonSlurper().parse(new File(pack,'Check_Catalog.json'))
    Set<String> seen=new HashSet<String>()
    for (Map module:catalog.modules) {
        File json=new File(output,module.file.replace('.groovy','.json'))
        int code=execute(module.file,'ModuleEntry.groovy',[module.file,json.path],
            new File(logs,module.file.replace('.groovy','.log')),180)
        if (code!=0) issues.add([module:module.file,problem:'child_exit',code:code])
        if (!json.isFile()) {
            issues.add([module:module.file,problem:'missing_result']);continue
        }
        Map report=(Map)new JsonSlurper().parse(json)
        List checks=report.checks instanceof List ? (List)report.checks : []
        List<String> ids=checks.collect{it.id?.toString()}
        if (ids.size()!=ids.toSet().size() || ids.toSet()!=module.expected_ids.toSet())
            issues.add([module:module.file,problem:'missing_extra_or_duplicate_check_id',observed:ids,expected:module.expected_ids])
        for (Map check:checks) {
            if (check.id==null || !seen.add(check.id.toString())) issues.add([problem:'nonunique_check_id',id:check.id])
            if (!(check.status in ['REPRODUCED','CONTROL_PASS','CONTROL_FAIL','OBSERVED_BEHAVIOUR','INCONCLUSIVE','NOT_REPRODUCED','TEST_ERROR','ERROR']))
                issues.add([problem:'unknown_check_status',id:check.id,status:check.status])
            if (check.status in ['TEST_ERROR','ERROR','CONTROL_FAIL']) issues.add([problem:'test_or_control_error',id:check.id])
            results.add(check+[module:module.file])
        }
    }
    support.save(new File(output,'Native_Checks.json'),[checks:results,coverage_issues:issues,
        expected_check_count:catalog.modules.sum{it.expected_ids.size()},actual_check_count:results.size(),
        classification:'These are explicit native software checks. Reproduced defects do not count how often they occurred in detector data.'])
    if (!nativeOnly) {
        int code=execute('INPUT_400K_OR_REQUESTED_SCOPE','SurveyEntry.groovy',
            [input.path,requested,output.path],new File(logs,'Input_Audit.log'),0)
        if (code!=0 || !new File(output,'Input_Audit.json').isFile())
            issues.add([problem:'input_survey_incomplete',child_exit:code])
        else inputResult=(Map)new JsonSlurper().parse(new File(output,'Input_Audit.json'))
    }
    boolean complete=issues.empty && (nativeOnly || inputResult!=null)
    Map counts=results.groupBy{it.status}.collectEntries{k,v -> [(k):v.size()]}
    Map finish=[status:complete?'AUDIT_EXECUTION_COMPLETE':'AUDIT_EXECUTION_INCOMPLETE',
        completed_utc:java.time.Instant.now().toString(),elapsed_seconds:(System.nanoTime()-started)/1e9,
        native_counts:counts,coverage_issues:issues,native_only:nativeOnly,
        selected_events:inputResult?.selected_events,events_read:inputResult?.events_read,
        extra_identical_event_copies:inputResult?.identical_payload_check?.extra_identical_copies,
        duplicate_verdict:nativeOnly?'NOT_CHECKED':inputResult==null?'INCOMPLETE':
            inputResult.identical_payload_check.extra_identical_copies==0?'NO_IDENTICAL_PAYLOAD_DUPLICATES_IN_SCANNED_SCOPE':'IDENTICAL_PAYLOAD_DUPLICATES_FOUND',
        unknown_bug_absence_certified:false,detector_reconstruction_performed:false,T0_changed:false,HIPO_written:false,events_removed:0,
        note:'Complete means the declared checks and requested input scan finished. It does not mean error-free input, a repaired reconstruction, or all possible bugs found.']
    support.save(new File(output,'Completion.json'),finish)
    String summary='TEST6 FRESH AUDIT\n'+
        'Execution: '+finish.status+'\n'+
        'Native checks: '+counts+'\n'+
        'Input events read: '+(inputResult==null?'not completed/requested':inputResult.events_read+' / '+inputResult.selected_events)+'\n'+
        'Duplicate check: '+finish.duplicate_verdict+'\n'+
        'Extra identical copies: '+finish.extra_identical_event_copies+'\n\n'+
        'All nonfinite cells encountered in schema-backed banks are listed in Nonfinite_Fields.tsv.gz.\n'+
        'Affected_Events.tsv.gz records every affected event; track joint counts distinguish rows from events.\n'+
        'A content hash only identifies duplicate candidates; every reported copy has a full-payload comparison.\n'+
        'No source events are removed and no HIPO, T0 table, calibration database or installed JAR is written.\n'+
        'Native check fixtures are independent software counterexamples, not a detector recook.\n'+
        'This finite audit does not prove the absence of every unknown software bug.\n'
    new File(output,'READ_ME_FIRST.txt').setText(summary,'UTF-8')
    finished=complete
} catch (Throwable failure) {
    issues.add([problem:'driver_failure',error:failure.toString()])
    support.save(new File(output,'Driver_Failed.json'),[status:'AUDIT_EXECUTION_INCOMPLETE',issues:issues])
    failure.printStackTrace(System.err)
}

// The archive is the deliverable. It contains reports only, never the detector HIPO or runtime JARs.
try {
    support.demand(archivePartial.createNewFile(),'Archive name is already in use')
    ZipOutputStream zip=new ZipOutputStream(new FileOutputStream(archivePartial))
    try {
        List<File> files=[]
        output.eachFileRecurse{File f -> if (f.isFile()) files.add(f)}
        for (File file:files.sort{it.path}) {
            String relative=output.toPath().relativize(file.toPath()).toString().replace(File.separatorChar,'/' as char)
            zip.putNextEntry(new ZipEntry(output.name+'/'+relative))
            file.withInputStream{it.transferTo(zip)}
            zip.closeEntry()
        }
    } finally {zip.close()}
    Files.move(archivePartial.toPath(),archive.toPath(),StandardCopyOption.ATOMIC_MOVE)
    println 'RESULTS ZIP: '+archive.path
    println(finished?'AUDIT EXECUTION COMPLETE':'AUDIT EXECUTION INCOMPLETE — inspect the result ZIP')
} catch (Throwable error) {
    finished=false;error.printStackTrace(System.err)
    println 'ARCHIVE INCOMPLETE; diagnostic directory retained: '+output.path
}
System.exit(finished?0:2)
