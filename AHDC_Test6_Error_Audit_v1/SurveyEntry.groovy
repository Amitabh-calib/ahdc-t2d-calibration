File pack=new File(System.getProperty('test6.audit.home')).canonicalFile
GroovyClassLoader loader=new GroovyClassLoader(getClass().classLoader)
Class io=loader.parseClass(new File(pack,'AuditSupport.groovy'))
io.demand(args.length==3,'Internal survey entry expects input, count, output directory')
File output=new File(args[2])
try {
    Class survey=loader.parseClass(new File(pack,'SurveyEvents.groovy'))
    Map result=(Map)survey.scan(new File(args[0]),args[1],output)
    println 'INPUT AUDIT FINISHED: '+result.events_read+' events; identical extra payloads='+result.identical_payload_check.extra_identical_copies
} catch (Throwable error) {
    io.save(new File(output,'Input_Audit_Failed.json'),[status:'INPUT_AUDIT_INCOMPLETE',error:error.toString(),
        note:'Partial TSV outputs may exist. This is not a completed scan.'])
    error.printStackTrace(System.err)
    System.exit(2)
}
