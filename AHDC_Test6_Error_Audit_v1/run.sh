#!/bin/sh
set -eu
audit_root=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
audit_java=${TEST6_AUDIT_JAVA:-/cvmfs/jlab.opensciencegrid.org/hallb/clas12/sw/linux-64/jdk/21.0.2/bin/java}
audit_coat=${TEST6_AUDIT_COAT_JAR:-/u/scigroup/cvmfs/hallb/clas12/sw/noarch/clara/5.0.2_14.2.0/plugins/clas12/lib/clas/coat-libs-14.2.0.jar}
audit_alert=${TEST6_AUDIT_ALERT_JAR:-/u/scigroup/cvmfs/hallb/clas12/sw/noarch/clara/5.0.2_14.2.0/plugins/clas12/lib/services/clas12detector-alert-14.2.0.jar}
audit_groovy=${TEST6_AUDIT_GROOVY_JAR:-/cvmfs/jlab.opensciencegrid.org/hallb/clas12/sw/noarch/groovy/4.0.20/lib/groovy-4.0.20.jar}
audit_json=${TEST6_AUDIT_GROOVY_JSON_JAR:-/cvmfs/jlab.opensciencegrid.org/hallb/clas12/sw/noarch/groovy/4.0.20/lib/groovy-json-4.0.20.jar}
[ -x "$audit_java" ] || { printf '%s\n' "Required Java not found: $audit_java" >&2; exit 2; }
for audit_file in "$audit_coat" "$audit_alert" "$audit_groovy" "$audit_json"; do
    [ -r "$audit_file" ] || { printf '%s\n' "Required native JAR not found: $audit_file" >&2; exit 2; }
done
if [ "$#" -eq 0 ]; then
    set -- rec_clas_022522.evio.00000-00009.NoDup400K.hipo 400000 AHDC_Test6_400K_Error_Audit_v1_Results
fi
unset CLASSPATH JAVA_TOOL_OPTIONS JDK_JAVA_OPTIONS
exec "$audit_java" -Xmx1g -Djava.awt.headless=true -Dtest6.audit.home="$audit_root" \
    -cp "$audit_coat:$audit_alert:$audit_groovy:$audit_json" \
    groovy.ui.GroovyMain "$audit_root/AuditMain.groovy" "$@"
