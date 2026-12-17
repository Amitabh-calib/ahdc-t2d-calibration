/* Read-only class origin and public API preflight.
 * Usage: VerifyNativeOrigins.groovy REQUEST.json RECEIPT.json
 * Request: {"coat":"/absolute/coat.jar", "alert":"/absolute/alert.jar",
 *           "groovy":"/absolute/groovy.jar"}
 * Optional: expected_sha256 with the same three keys.
 * The caller must first verify archives against the frozen official identities.
 * No engine/provider is instantiated. No reconstruction, fit, or CCDB call runs.
 */
import groovy.json.JsonOutput
import groovy.json.JsonSlurper
import java.nio.charset.StandardCharsets
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import java.security.MessageDigest
import java.util.zip.ZipFile

class NativeOrigins {
    static void need(boolean value,String message){if(!value)throw new IllegalStateException(message)}
    static String sha(File file){
        MessageDigest md=MessageDigest.getInstance('SHA-256')
        file.withInputStream{stream->byte[] bytes=new byte[1048576];int n
            while((n=stream.read(bytes))!=-1)if(n>0)md.update(bytes,0,n)}
        md.digest().encodeHex().toString()
    }
    static String shaBytes(byte[] bytes){MessageDigest.getInstance('SHA-256').digest(bytes).encodeHex().toString()}
    static void run(File request,File output){
        need(request.isFile(),'Native origin request is missing')
        need(!output.exists(),'Native origin receipt already exists')
        Map q=(Map)new JsonSlurper().parse(request)
        Map<String,File> jars=[:]
        Map<String,Map> identities=[:]
        for(String key:['coat','alert','groovy']){
            need(q[key] instanceof CharSequence,'Expected scalar native JAR path: '+key)
            File f=new File(q[key].toString()).canonicalFile
            need(f.isFile()&&f.canRead(),'Missing expected native JAR: '+key)
            jars[key]=f
            String digest=sha(f)
            if(q.expected_sha256!=null){
                need(q.expected_sha256 instanceof Map && q.expected_sha256[key] instanceof CharSequence,
                     'Missing expected native JAR SHA256: '+key)
                need(digest==q.expected_sha256[key].toString(),'Native JAR checksum differs: '+key)
            }
            identities[key]=[path:f.path,bytes:f.length(),sha256:digest]
        }
        Map<String,String> expected=[
            'org.jlab.service.ahdc.AHDCEngine':'alert',
            'org.jlab.service.alert.ALERTEngine':'alert',
            'org.jlab.service.atof.ATOFEngine':'alert',
            'org.jlab.rec.ahdc.Hit.HitReader':'alert',
            'org.jlab.rec.ahdc.KalmanFilter.KalmanFilter':'alert',
            'org.jlab.clas.swimtools.MagFieldsEngine':'coat',
            'org.jlab.groot.fitter.ParallelSliceFitter':'coat',
            'org.jlab.groot.fitter.DataFitter':'coat',
            'org.jlab.groot.fitter.FitterFunction':'coat',
            'org.jlab.detector.calib.utils.DatabaseConstantProvider':'coat',
            'org.jlab.groot.math.F1D':'coat',
            'org.jlab.groot.data.H2F':'coat',
            'org.jlab.jnp.hipo4.io.HipoReader':'coat',
            'org.jlab.jnp.hipo4.data.Event':'coat',
            'org.jlab.utils.groups.IndexedTable':'coat',
            'groovy.lang.GroovySystem':'groovy'
        ]
        ClassLoader loader=NativeOrigins.class.classLoader
        Map<String,Class> loaded=[:];Map<String,Map> origins=[:]
        for(def item:expected.entrySet()){
            String name=item.key,artifact=item.value
            Class c=Class.forName(name,false,loader)
            need(c.protectionDomain?.codeSource?.location!=null,'Native class has no code source: '+name)
            File actual=new File(c.protectionDomain.codeSource.location.toURI()).canonicalFile
            need(actual==jars[artifact],'Unexpected class origin for '+name+': '+actual+'; expected '+jars[artifact])
            String resource=name.replace('.','/')+'.class'
            ZipFile archive=new ZipFile(actual)
            byte[] bytes
            try{
                def entry=archive.getEntry(resource)
                need(entry!=null&&!entry.isDirectory(),'Native class missing from its reported JAR: '+name)
                bytes=archive.getInputStream(entry).bytes
            }finally{archive.close()}
            List<String> locations=Collections.list(loader.getResources(resource)).collect{it.toString()}
            need(!locations.isEmpty(),'Native class resource is not visible: '+name)
            loaded[name]=c
            origins[name]=[expected_artifact:artifact,jar:actual.path,jar_sha256:identities[artifact].sha256,
                          class_entry:resource,class_bytes:bytes.length,class_sha256:shaBytes(bytes),
                          visible_resource_locations:locations,initialization_requested:false]
        }
        // Public API lookup only: none of these methods is invoked.
        Map<String,String> api=[:]
        Class provider=loaded['org.jlab.detector.calib.utils.DatabaseConstantProvider']
        def read=provider.getMethod('readTable',String.class,Integer.TYPE)
        need(read.returnType==loaded['org.jlab.utils.groups.IndexedTable'],'Wrong native readTable return type')
        api.native_geometry_readTable=read.toString()
        Class psf=loaded['org.jlab.groot.fitter.ParallelSliceFitter']
        for(String method:['getMeanSlices','getSigmaSlices','getInspectFitsPane'])api[method]=psf.getMethod(method).toString()
        api.fitSlicesX=psf.getMethod('fitSlicesX',Integer.TYPE).toString()
        api.setFitMode=psf.getMethod('setFitMode',String.class).toString()
        api.setBackgroundOrder=psf.getMethod('setBackgroundOrder',Integer.TYPE).toString()
        api.F1D_evaluate=loaded['org.jlab.groot.math.F1D'].getMethod('evaluate',Double.TYPE).toString()
        api.H2F_setBinContent=loaded['org.jlab.groot.data.H2F'].getMethod('setBinContent',Integer.TYPE,Integer.TYPE,Double.TYPE).toString()
        api.HipoReader_getEventCount=loaded['org.jlab.jnp.hipo4.io.HipoReader'].getMethod('getEventCount').toString()
        api.HipoReader_nextEvent=loaded['org.jlab.jnp.hipo4.io.HipoReader'].getMethod('nextEvent',loaded['org.jlab.jnp.hipo4.data.Event']).toString()
        List<String> dataFit=loaded['org.jlab.groot.fitter.DataFitter'].methods.findAll{it.name=='fit'}.collect{it.toString()}.sort()
        need(!dataFit.isEmpty(),'Native DataFitter.fit API missing')
        Map report=[status:'NATIVE_ORIGIN_API_PASS',java:System.getProperty('java.version'),groovy:GroovySystem.version,
                    expected_jars:identities,checksum_assertions_requested:q.expected_sha256!=null,
                    classes:origins,public_api:api,DataFitter_fit_overloads:dataFit,
                    native_engine_instantiated:false,native_provider_instantiated:false,native_class_initialization_requested:false,
                    reconstruction_run:false,fit_run:false,calibration_read:false,calibration_write:false,
                    note:'Archive official identities are checked by the caller; this probe verifies actual class origins and public signatures only.']
        output.parentFile.mkdirs();File temporary=new File(output.path+'.tmp')
        need(!temporary.exists(),'Native origin temporary receipt already exists')
        temporary.setText(JsonOutput.prettyPrint(JsonOutput.toJson(report))+'\n','UTF-8')
        Files.move(temporary.toPath(),output.toPath(),StandardCopyOption.ATOMIC_MOVE)
        println 'NATIVE ORIGIN/API PASS: '+origins.size()+' classes from expected JARs; no native calculation or CCDB access'
    }
}
if(args.length!=2)throw new IllegalArgumentException('Usage: VerifyNativeOrigins.groovy REQUEST.json RECEIPT.json')
NativeOrigins.run(new File(args[0]),new File(args[1]).canonicalFile)
