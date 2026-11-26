#ifndef ORB_COMPONENT_PROFILE_H
#define ORB_COMPONENT_PROFILE_H
// Component workload observer. No KeyFrame ownership or functional state is changed.
#ifndef ORB_KF_PROFILER
#define ORB_KF_PROFILER 0
#endif
#include <chrono>
#include <cstdint>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <map>
#include <string>
#include <sys/resource.h>
#include <time.h>
namespace component_profile {
inline double now() { timespec t;clock_gettime(CLOCK_MONOTONIC,&t);return t.tv_sec+t.tv_nsec*1e-9; }
inline double cpu(const timeval& t){return t.tv_sec+t.tv_usec*1e-6;}
inline std::map<std::string,uint64_t> io() {
    std::map<std::string,uint64_t> r;std::ifstream f("/proc/self/io");std::string k;uint64_t v;
    while(f>>k>>v)r[k.substr(0,k.size()-1)]=v;return r;
}
inline uint64_t mix(uint64_t h,uint64_t v){return (h^v)*1099511628211ULL;}
inline void checkpoint(const char* name,const std::string& fields="") {
#if ORB_KF_PROFILER
    std::cout<<"{\"type\":\"checkpoint\",\"phase\":\""<<name<<"\",\"time\":"<<std::setprecision(17)<<now()<<fields<<"}"<<std::endl;
    char token;if(!std::cin.get(token))throw std::runtime_error("Sampler disconnected");
#endif
}
// Wall benchmark timers/results remain enabled in both builds to compare hook overhead.
// Optional phase events, resource counters and sampler handshakes disappear when OFF.
template<class F>double phase(const char* name,uint64_t operations,F work) {
#if ORB_KF_PROFILER
    auto before=io();rusage a,b;getrusage(RUSAGE_SELF,&a);
    std::cout<<"{\"type\":\"begin\",\"phase\":\""<<name<<"\",\"time\":"<<std::setprecision(17)<<now()<<"}"<<std::endl;
#endif
    const double start=now();work();const double end=now();
#if ORB_KF_PROFILER
    getrusage(RUSAGE_SELF,&b);auto after=io();
#endif
    std::cout<<"{\"type\":\"metric\",\"phase\":\""<<name<<"\",\"start\":"<<std::setprecision(17)<<start<<",\"end\":"<<end
             <<",\"seconds\":"<<end-start<<",\"operations\":"<<operations;
#if ORB_KF_PROFILER
    std::cout<<",\"user_s\":"<<cpu(b.ru_utime)-cpu(a.ru_utime)<<",\"system_s\":"<<cpu(b.ru_stime)-cpu(a.ru_stime)
             <<",\"minor_faults\":"<<b.ru_minflt-a.ru_minflt<<",\"major_faults\":"<<b.ru_majflt-a.ru_majflt;
    for(const char* k:{"rchar","syscr","read_bytes"})std::cout<<",\""<<k<<"\":"<<after[k]-before[k];
#endif
    std::cout<<"}"<<std::endl;return end-start;
}
inline std::string count(const char* name,uint64_t value){return std::string(",\"")+name+"\":"+std::to_string(value);}
}
// Suppress argument evaluation as well as output when the observer is disabled.
#if ORB_KF_PROFILER
#define ORB_COMPONENT_CHECKPOINT(...) ::component_profile::checkpoint(__VA_ARGS__)
#else
#define ORB_COMPONENT_CHECKPOINT(...) do {} while (0)
#endif
#endif
