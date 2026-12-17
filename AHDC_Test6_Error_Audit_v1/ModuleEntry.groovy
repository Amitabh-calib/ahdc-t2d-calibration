import groovy.json.JsonSlurper

File pack=new File(System.getProperty('test6.audit.home')).canonicalFile
GroovyClassLoader loader=new GroovyClassLoader(getClass().classLoader)
Class io=loader.parseClass(new File(pack,'AuditSupport.groovy'))
io.demand(args.length==2,'Internal module entry expects module filename and output JSON')
String filename=args[0]
io.demand(filename==new File(filename).name && filename.endsWith('.groovy'),'Invalid module name')
File output=new File(args[1])
long start=System.nanoTime()
try {
    File source=new File(pack,'native/'+filename)
    loader.parseClass(source)
    Class checks=loader.loadClass(filename.substring(0,filename.length()-7))
    List results=(List)checks.run()
    io.demand(results!=null && !results.empty,'A native audit module returned no checks')
    io.save(output,[module:filename,source_sha256:io.sha256(source),
        fixture_scope:'Fresh declared software fixtures; not detector-event reconstruction.',
        elapsed_seconds:(System.nanoTime()-start)/1e9,checks:results])
    results.each{println it.status+' | '+it.id}
    System.exit(results.any{it.status in ['TEST_ERROR','ERROR','CONTROL_FAIL']}?2:0)
} catch (Throwable error) {
    if (!output.exists()) io.save(output,[module:filename,status:'MODULE_ERROR',error:error.toString()])
    error.printStackTrace(System.err)
    System.exit(2)
}
