import groovy.json.JsonOutput
import groovy.json.JsonSlurper
import java.security.MessageDigest
import java.nio.file.Files
import java.nio.file.StandardCopyOption

class AuditSupport {
    static void demand(boolean valid, String explanation) {
        if (!valid) throw new IllegalStateException(explanation)
    }
    static String sha256(File file) {
        MessageDigest digest=MessageDigest.getInstance('SHA-256')
        file.withInputStream{ stream ->
            byte[] chunk=new byte[1024*1024]
            int count
            while ((count=stream.read(chunk))>=0) if (count>0) digest.update(chunk,0,count)
        }
        digest.digest().encodeHex().toString()
    }
    static Object safe(Object object) {
        if (object==null) return null
        if (object instanceof Double || object instanceof Float)
            return Double.isFinite(((Number)object).doubleValue()) ? object : object.toString()
        if (object instanceof Map) return object.collectEntries{k,v -> [(k.toString()):safe(v)]}
        if (object instanceof Collection) return object.collect{safe(it)}
        if (object.class.isArray()) return (0..<java.lang.reflect.Array.getLength(object)).collect{safe(java.lang.reflect.Array.get(object,it))}
        return object
    }
    static void save(File file, Object object) {
        File partial=new File(file.path+'.partial')
        demand(!file.exists() && partial.createNewFile(),'Refusing to replace '+file)
        partial.setText(JsonOutput.prettyPrint(JsonOutput.toJson(safe(object)))+'\n','UTF-8')
        Files.move(partial.toPath(),file.toPath(),StandardCopyOption.ATOMIC_MOVE)
    }
    static Map verify(File pack, ClassLoader loader) {
        Map spec=(Map)new JsonSlurper().parse(new File(pack,'Official_Runtime.json'))
        Map jars=[:], classes=[:]
        List<File> paths=System.getProperty('java.class.path').split(java.util.regex.Pattern.quote(File.pathSeparator)).collect{new File(it).canonicalFile}
        demand(paths.size()==spec.jars.size(),'Unexpected class path; use the supplied launcher')
        for (File path:paths) {
            Map expected=spec.jars[path.name]
            demand(expected!=null && path.isFile(),'Unexpected or missing native JAR '+path)
            String digest=sha256(path)
            demand(digest==expected.sha256 && path.length()==expected.bytes,'Native JAR differs from the pinned official distribution: '+path)
            jars[path.name]=[path:path.path,bytes:path.length(),sha256:digest]
        }
        spec.classes.each{ String name,Map expected ->
            Class type=Class.forName(name,false,loader)
            File location=new File(type.protectionDomain.codeSource.location.toURI()).canonicalFile
            demand(location.name==expected.jar && paths.contains(location),'Unexpected defining JAR for '+name)
            String key=name.replace('.','/')+'.class'
            List urls=Collections.list(loader.getResources(key))
            demand(urls.size()==1,'Multiple visible native definitions of '+name)
            byte[] bytes=loader.getResourceAsStream(key).withCloseable{it.readAllBytes()}
            String digest=MessageDigest.getInstance('SHA-256').digest(bytes).encodeHex().toString()
            demand(digest==expected.sha256,'Loaded native class differs: '+name)
            classes[name]=[jar:location.name,sha256:digest]
        }
        Map payload=(Map)new JsonSlurper().parse(new File(pack,'Executable_SHA256.json'))
        payload.each{String name,String expected ->
            File path=new File(pack,name).canonicalFile
            demand(path.path.startsWith(pack.canonicalPath+File.separator),'Invalid executable manifest entry')
            demand(path.isFile() && sha256(path)==expected,'Diagnostic code/schema changed: '+name)
        }
        return [status:'PINNED_OFFICIAL_RUNTIME_VERIFIED',java:System.getProperty('java.version'),
            java_vendor:System.getProperty('java.vendor'),jars:jars,classes:classes,
            fresh_executable_sha256:payload,
            origin:spec.origin,
            note:'This freshly generated identity record does not load a prior audit result or prior event mapping.']
    }
}
