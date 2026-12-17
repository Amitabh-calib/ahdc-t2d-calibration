"""Native dependency identities for the supported Run022522 study.

Checksums identify the exact dependency files used in compatibility checks.
The verified farm COATJAVA archive has identical entry names and bytes to the
official release; only entry order/container bytes differ. Unknown archives
remain rejected even when they report the same version.
"""

JAVA_MAJOR = 21
COATJAVA_VERSION = "14.2.0"
COATJAVA_JAR_NAME = "coat-libs-14.2.0.jar"
COATJAVA_JAR_SHA256 = "80b9862250f672c2d6e7fa034a6b9780bc3dbc83eb95b03e7ed508d7123c51c2"
# Verified from the uploaded ifarm2402 runtime: all 24,508 entries compared by
# name and uncompressed bytes; no changed, added, removed or duplicate entries.
# Keep the official download pin above separate from this local archive pin.
COATJAVA_FARM_JAR_SHA256 = "a127cabd3242066fc49c764592e6538491a934ca95e96a2fd74b2f97de0fdeb7"
GROOVY_VERSION = "4.0.20"
GROOVY_JARS = {
    "groovy-4.0.20.jar": {
        "sha256": "5f546d6c808853bb55914e50c693ab1bd8d60705bd69cd906d2535b9ab2f4803",
        "symbolic_name": "groovy",
        "required_class": "groovy/lang/GroovySystem.class",
    },
    "groovy-json-4.0.20.jar": {
        "sha256": "1e39afb3cd7f0cdcaa4a04d0e2bb9a1b3d1e12d388d7db94837c0aa80b5c78cd",
        "symbolic_name": "groovy-json",
        "required_class": "groovy/json/JsonSlurper.class",
    },
}
