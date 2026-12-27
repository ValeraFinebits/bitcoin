(use-modules (gnu packages base)
             (gnu packages bash)
             (gnu packages cmake)
             (gnu packages linux)
             (gnu packages ninja)
             (guix gexp)
             (guix modules))

(define inputs
  (local-file (string-append (getenv "RUNNER_TEMP") "/ftlc")
              "ftlc-inputs" #:recursive? #t))

(computed-file
 "bitcoin-ftlc"
 (with-imported-modules (source-module-closure '((guix build utils)))
   #~(begin
       (use-modules (guix build utils))
       (set-path-environment-variable "PATH" '("bin")
                                      (list #$bash-minimal #$coreutils-minimal
                                            #$binutils #$cmake-minimal #$ninja))
       (setenv "SOURCE_DATE_EPOCH" #$(getenv "SOURCE_DATE_EPOCH"))
       (setenv "TARGETS" #$(getenv "TARGETS"))
       (setenv "CMAKE_PREFIX_PATH" #$(file-append inputs "/lib/x86_64-linux-gnu/cmake"))
       (setenv "FTLC_INCLUDES" (string-append "-I" #$inputs "/include -I"
                                               #$linux-libre-headers-6.1 "/include"))
       (let ((build (string-append (getcwd) "/build")))
         (chdir #$inputs)
         (invoke "bash" #$(local-file "ftlc-build.bash") build "3")
         (copy-recursively (string-append build "/bin") #$output)))))
